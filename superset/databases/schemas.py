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

# pylint: disable=unused-argument, too-many-lines

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, TYPE_CHECKING, TypedDict

from flask import current_app
from flask_babel import lazy_gettext as _
from marshmallow import (
    EXCLUDE,
    fields,
    post_load,
    pre_load,
    Schema,
    validates,
    validates_schema,
)
from marshmallow.validate import Length, OneOf, Range, Regexp, ValidationError
from sqlalchemy import MetaData
from werkzeug.datastructures import FileStorage

from superset import db, is_feature_enabled, security_manager
from superset.commands.database.exceptions import DatabaseInvalidError
from superset.commands.database.ssh_tunnel.exceptions import (
    SSHTunnelingNotEnabledError,
    SSHTunnelInvalidCredentials,
    SSHTunnelMissingCredentials,
)
from superset.commands.database.uploaders.base import UploadFileType
from superset.commands.database.utils import (
    import_connection_identity_changed,
    OAUTH2_ENDPOINT_FIELDS,
)
from superset.constants import EMBEDDED_CREDENTIALS_KEY, PASSWORD_MASK
from superset.databases.types import (  # pylint:disable=unused-import
    encrypted_field_properties,  # noqa: F401
    EncryptedDict,  # noqa: F401
    EncryptedString,  # noqa: F401
)
from superset.databases.utils import (
    embedded_credentials_error,
    embedded_credentials_incomplete,
    embedded_credentials_present,
    make_url_safe,
)
from superset.db_engine_specs import get_engine_spec
from superset.db_engine_specs.base import BaseEngineSpec
from superset.exceptions import CertificateException, SupersetSecurityException
from superset.models.core import ConfigurationMethod, Database
from superset.security.analytics_db_safety import check_sqlalchemy_uri
from superset.utils import json
from superset.utils.core import markdown, parse_ssl_cert
from superset.utils.json import get_masked_fields
from superset.utils.oauth2 import oauth2_client_info_configured

if TYPE_CHECKING:
    from superset.db_engine_specs.base import BaseEngineSpec

database_schemas_query_schema = {
    "type": "object",
    "properties": {
        "force": {"type": "boolean"},
        "upload_allowed": {"type": "boolean"},
        "catalog": {"type": "string"},
    },
}

database_catalogs_query_schema = {
    "type": "object",
    "properties": {"force": {"type": "boolean"}},
}

database_tables_query_schema = {
    "type": "object",
    "properties": {
        "force": {"type": "boolean"},
        "schema_name": {"type": "string"},
        "catalog_name": {"type": "string"},
    },
    "required": ["schema_name"],
}

database_name_description = "A database name to identify this connection."
port_description = "Port number for the database connection."
cache_timeout_description = (
    "Duration (in seconds) of the caching timeout for charts of this database. "
    "A timeout of 0 indicates that the cache never expires, and -1 bypasses the "
    "cache. Note this defaults to the global timeout if undefined."
)
expose_in_sqllab_description = "Expose this database to SQLLab"
allow_run_async_description = (
    "Operate the database in asynchronous mode, meaning "
    "that the queries are executed on remote workers as opposed "
    "to on the web server itself. "
    "This assumes that you have a Celery worker setup as well "
    "as a results backend. Refer to the installation docs "
    "for more information."
)
allow_file_upload_description = (
    "Allow to upload CSV file data into this database"
    "If selected, please set the schemas allowed for csv upload in Extra."
)
allow_ctas_description = "Allow CREATE TABLE AS option in SQL Lab"
allow_cvas_description = "Allow CREATE VIEW AS option in SQL Lab"
allow_dml_description = (
    "Allow users to run non-SELECT statements (UPDATE, DELETE, CREATE, ...) in SQL Lab"
)
configuration_method_description = (
    "Configuration_method is used on the frontend to "
    "inform the backend whether to explode parameters "
    "or to provide only a sqlalchemy_uri."
)
impersonate_user_description = (
    "If Presto, all the queries in SQL Lab are going to be executed as the "
    "currently logged on user who must have permission to run them.<br/>"
    "If Hive and hive.server2.enable.doAs is enabled, will run the queries as "
    "service account, but impersonate the currently logged on user "
    "via hive.server2.proxy.user property."
)
force_ctas_schema_description = (
    "When allowing CREATE TABLE AS option in SQL Lab, "
    "this option forces the table to be created in this schema"
)
encrypted_extra_description = markdown(
    "JSON string containing additional connection configuration.<br/>"
    "This is used to provide connection information for systems like "
    "Hive, Presto, and BigQuery, which do not conform to the username:password "
    "syntax normally used by SQLAlchemy.",
    True,
)
extra_description = markdown(
    "JSON string containing extra configuration elements.<br/>"
    "1. The ``engine_params`` object gets unpacked into the "
    "[sqlalchemy.create_engine]"
    "(https://docs.sqlalchemy.org/en/latest/core/engines.html#"
    "sqlalchemy.create_engine) call, while the ``metadata_params`` "
    "gets unpacked into the [sqlalchemy.MetaData]"
    "(https://docs.sqlalchemy.org/en/rel_1_0/core/metadata.html"
    "#sqlalchemy.schema.MetaData) call.<br/>"
    "2. The ``metadata_cache_timeout`` is a cache timeout setting "
    "in seconds for metadata fetch of this database. Specify it as "
    '**"metadata_cache_timeout": {"schema_cache_timeout": 600, '
    '"table_cache_timeout": 600}**. '
    "If unset, cache will not be enabled for the functionality. "
    "A timeout of 0 indicates that the cache never expires.<br/>"
    "3. The ``schemas_allowed_for_file_upload`` is a comma separated list "
    "of schemas that CSVs are allowed to upload to. "
    'Specify it as **"schemas_allowed_for_file_upload": '
    '["public", "csv_upload"]**. '
    "If database flavor does not support schema or any schema is allowed "
    "to be accessed, just leave the list empty<br/>"
    "4. The ``version`` field is a string specifying the this db's version. "
    "This should be used with Presto DBs so that the syntax is correct<br/>"
    "5. The ``allows_virtual_table_explore`` field is a boolean specifying "
    "whether or not the Explore button in SQL Lab results is shown.<br/>"
    "6. The ``disable_data_preview`` field is a boolean specifying whether or not data "
    "preview queries will be run when fetching table metadata in SQL Lab.<br/>"
    "7. The ``disable_drill_to_detail`` field is a boolean specifying whether or not "
    "drill to detail is disabled for the database.<br/>"
    "8. The ``allow_multi_catalog`` indicates if the database allows changing "
    "the default catalog when running queries and creating datasets.<br/>"
    "9. The ``disable_sampling_read_limit_override`` field is a boolean "
    "specifying whether system-generated sampling queries (filter values, "
    "samples/preview, datetime format detection) that an engine rejects with "
    "a read-limit error should fail outright instead of being retried once "
    "with the engine's bounded-read override. Only affects engines that "
    "implement such an override.",
    True,
)
get_export_ids_schema = {
    "type": "array",
    "items": {"type": "integer"},
    "example": [1, 2, 3],
}
sqlalchemy_uri_description = markdown(
    "Refer to the "
    "[SqlAlchemy docs]"
    "(https://docs.sqlalchemy.org/en/rel_1_2/core/engines.html#"
    "database-urls) "
    "for more information on how to structure your URI.",
    True,
)
server_cert_description = markdown(
    "Optional CA_BUNDLE contents to validate HTTPS requests. Only available "
    "on certain database engines.",
    True,
)

openapi_spec_methods_override = {
    "get_list": {
        "get": {
            "summary": "Get a list of databases",
            "description": "Gets a list of databases, use Rison or JSON query "
            "parameters for filtering, sorting, pagination and "
            " for selecting specific columns and metadata.",
        }
    },
    "info": {"get": {"summary": "Get metadata information about this API resource"}},
}


def sqlalchemy_uri_validator(value: str) -> str:
    """
    Validate if it's a valid SQLAlchemy URI and refuse SQLite by default
    """
    try:
        uri = make_url_safe(value.strip())
    except DatabaseInvalidError as ex:
        raise ValidationError(
            [
                _(
                    "Invalid connection string, a valid string usually follows: "
                    "backend+driver://user:password@database-host/database-name"
                )
            ]
        ) from ex
    if current_app.config.get("PREVENT_UNSAFE_DB_CONNECTIONS", True):
        try:
            check_sqlalchemy_uri(uri)
        except SupersetSecurityException as ex:
            raise ValidationError([str(ex)]) from ex
    return value


def server_cert_validator(value: str) -> str:
    """
    Validate the server certificate
    """
    if value:
        try:
            parse_ssl_cert(value)
        except CertificateException as ex:
            raise ValidationError([_("Invalid certificate")]) from ex
    return value


def encrypted_extra_validator(value: str | None) -> None:
    """
    Validate that encrypted extra is a valid JSON string
    """
    if value:
        try:
            encrypted_extra = json.loads(value)
        except json.JSONDecodeError as ex:
            raise ValidationError(
                [_("Field cannot be decoded by JSON. %(msg)s", msg=str(ex))]
            ) from ex

        if not isinstance(encrypted_extra, dict):
            raise ValidationError(
                [
                    _(
                        "Encrypted extra field must be a mapping"
                        " from string keys to values."
                    )
                ]
            )


def masked_encrypted_extra_validator(value: str) -> None:
    """
    Validate that `masked_encrypted_extra` is a valid non-empty JSON string
    """
    if value == "{}":
        raise ValidationError([_("Field cannot be empty.")])
    encrypted_extra_validator(value)


_MAX_ECHOED_VALUE_LENGTH = 50


def _describe_invalid_value(value: Any) -> str:
    """
    Render a rejected value for an error message as JSON, truncated so that
    arbitrarily large payloads are not echoed back.
    """
    try:
        text = json.dumps(value)
    except (TypeError, ValueError):
        text = repr(value)
    if len(text) > _MAX_ECHOED_VALUE_LENGTH:
        text = f"{text[:_MAX_ECHOED_VALUE_LENGTH]}..."
    return text


def extra_validator(value: str) -> str:  # noqa: C901
    """
    Validate that extra is a valid JSON string, and that metadata_params
    keys are on the call signature for SQLAlchemy Metadata
    """
    if value:
        try:
            extra_ = json.loads(value)
        except json.JSONDecodeError as ex:
            raise ValidationError(
                [_("Field cannot be decoded by JSON. %(msg)s", msg=str(ex))]
            ) from ex

        if not isinstance(extra_, dict):
            raise ValidationError(
                [_("Extra field must be a mapping from string keys to values.")]
            )

        # ``metadata_params`` is unpacked into ``MetaData(**metadata_params)``,
        # so when present it must be a mapping. Without this check a scalar
        # (``null``, a number, a boolean) raises a ``TypeError`` in the loop
        # below, and a string or list is iterated item by item and reported as
        # an invalid key.
        metadata_params = extra_.get("metadata_params", {})
        if not isinstance(metadata_params, dict):
            raise ValidationError(
                [
                    _(
                        "The metadata_params in Extra field must be a mapping "
                        "from string keys to values."
                    )
                ]
            )

        metadata_signature = inspect.signature(MetaData)
        for key in metadata_params:
            if key not in metadata_signature.parameters:
                raise ValidationError(
                    [
                        _(
                            "The metadata_params in Extra field "
                            "is not configured correctly. The key "
                            "%(key)s is invalid.",
                            key=key,
                        )
                    ]
                )

        # Only validate when the key is present. An absent key means "unset"
        # (the cache is simply not configured), which is valid. When the key
        # is present it must be a mapping — this rejects an explicit ``null``
        # as well as other non-dict values (0, "", []), keeping the API in
        # sync with ``ImportV1DatabaseExtraSchema`` (whose ``fields.Dict`` also
        # rejects null) and avoiding a stored ``null`` that would break the
        # ``Database.metadata_cache_timeout`` accessors.
        if "metadata_cache_timeout" in extra_:
            metadata_cache_timeout = extra_["metadata_cache_timeout"]
            if not isinstance(metadata_cache_timeout, dict):
                raise ValidationError(
                    [
                        _(
                            "The metadata_cache_timeout must be a mapping from "
                            "string keys to non-negative integer values."
                        )
                    ]
                )
            for key in (
                "schema_cache_timeout",
                "table_cache_timeout",
                "catalog_cache_timeout",
            ):
                # An absent key is unset (valid). When the key is present the
                # value must be a non-negative integer. A present ``null`` and
                # booleans (``bool`` is a subclass of ``int`` in Python) are
                # rejected too, matching the import schema's ``fields.Integer``
                # (no ``allow_none``, rejects booleans) and preventing an
                # enabled-but-invalid state in the model accessors.
                if key not in metadata_cache_timeout:
                    continue
                timeout = metadata_cache_timeout[key]
                if (
                    isinstance(timeout, bool)
                    or not isinstance(timeout, int)
                    or timeout < 0
                ):
                    raise ValidationError(
                        [
                            _(
                                "The %(key)s in metadata_cache_timeout must be a "
                                "non-negative integer, but received %(value)s. "
                                "Enter a whole number of seconds (0 or greater) "
                                "under Advanced > Performance.",
                                key=key,
                                value=_describe_invalid_value(timeout),
                            )
                        ]
                    )
    return value


class DatabaseParametersSchemaMixin:  # pylint: disable=too-few-public-methods
    """
    Allow SQLAlchemy URI to be passed as separate parameters.

    This mixin is a first step in allowing the users to test, create and
    edit databases without having to know how to write a SQLAlchemy URI.
    Instead, each database defines the parameters that it takes (eg,
    username, password, host, etc.) and the SQLAlchemy URI is built from
    these parameters.

    When using this mixin make sure that `sqlalchemy_uri` is not required.
    """

    database_id: int | None = None
    # Whether loading the schema stores the connection. A connection test carries
    # the submitted Secure Extra but never saves it.
    saves_connection: bool = False
    # A saved mask would become the credential, so saving needs a secret behind it.
    masks_need_stored_secret = True

    # Whether the validated parameters that name an authentication method are kept
    # in the loaded data, so the command can apply them to the stored
    # ``encrypted_extra`` (updates that carry none) and check whether they reuse a
    # stored credential.
    carry_auth_parameters = False

    engine = fields.String(
        allow_none=True, metadata={"description": "SQLAlchemy engine to use"}
    )
    driver = fields.String(
        allow_none=True, metadata={"description": "SQLAlchemy driver to use"}
    )
    parameters = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        metadata={"description": "DB-specific parameters for configuration"},
    )
    configuration_method = fields.Enum(
        ConfigurationMethod,
        by_value=True,
        metadata={"description": configuration_method_description},
        load_default=ConfigurationMethod.SQLALCHEMY_FORM,
    )

    @pre_load
    def build_sqlalchemy_uri(self, data: Any, **kwargs: Any) -> Any:
        """
        Build SQLAlchemy URI from separate parameters.

        This is used for databases that support being configured by individual
        parameters (eg, username, password, host, etc.), instead of requiring
        the constructed SQLAlchemy URI to be passed.
        """
        if not isinstance(data, dict):
            # Not a mapping (eg. the client sent a JSON list/string/etc as
            # the request body). Let marshmallow's own type validation
            # raise the usual "Invalid input type" error instead of
            # crashing here with a TypeError.
            return data
        parameters = data.pop("parameters", {})
        if not isinstance(parameters, dict):
            # `parameters` is a client-controlled nested payload; if it's
            # not a mapping (eg. a list or string), raise a normal
            # validation error instead of crashing with
            # "TypeError: pop expected at most 1 argument, got 2" below.
            raise ValidationError({"parameters": [_("Not a valid mapping type.")]})
        # TODO(AAfghahi) standardize engine.
        engine = (
            data.pop("engine", None)
            or parameters.pop("engine", None)
            or data.pop("backend", None)
        )
        driver = data.pop("driver", None)

        configuration_method = data.get("configuration_method")
        if configuration_method == ConfigurationMethod.DYNAMIC_FORM:
            if not engine:
                raise ValidationError(
                    [
                        _(
                            "An engine must be specified when passing "
                            "individual parameters to a database."
                        )
                    ]
                )
            engine_spec = get_engine_spec(engine, driver)

            if not hasattr(engine_spec, "build_sqlalchemy_uri") or not hasattr(
                engine_spec, "parameters_schema"
            ):
                raise ValidationError(
                    [
                        _(
                            'Engine spec "InvalidEngine" does not support '
                            "being configured via individual parameters."
                        )
                    ]
                )

            # validate parameters
            parameters = engine_spec.parameters_schema.load(parameters)

            encrypted_extra, carry_parameters = self._encrypted_extra_from_form(
                data, engine_spec, parameters
            )
            if carry_parameters:
                data["parameters"] = parameters

            if hasattr(engine_spec, "get_extra_from_parameters"):
                extra = engine_spec.get_extra_from_parameters(
                    parameters, data.get("extra")
                )
                if extra is not None:
                    data["extra"] = extra
            data["sqlalchemy_uri"] = engine_spec.build_sqlalchemy_uri(
                parameters,
                encrypted_extra,
            )

        return data

    def _encrypted_extra_from_form(
        self,
        data: dict[str, Any],
        engine_spec: Any,
        parameters: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """
        Fold form parameters into the Secure Extra on ``data``.

        Returns the resulting Secure Extra and whether the validated parameters
        should be carried on ``data`` for the update command.
        """
        serialized_encrypted_extra = data.get("masked_encrypted_extra") or "{}"
        try:
            encrypted_extra = json.loads(serialized_encrypted_extra)
            well_formed = isinstance(encrypted_extra, dict)
        except json.JSONDecodeError:
            encrypted_extra = {}
            well_formed = False

        # An update that names an authentication method but carries no
        # ``masked_encrypted_extra`` is applied to the stored settings by the
        # update command, which can see them.
        carry_parameters = self.carry_auth_parameters and bool(
            parameters.get("auth_method")
        )
        defer_to_stored = (
            carry_parameters
            and self.database_id is not None
            and "masked_encrypted_extra" not in data
        )

        if well_formed and hasattr(engine_spec, "get_encrypted_extra_from_parameters"):
            stored = self._stored_encrypted_extra(data)
            form_encrypted_extra = engine_spec.get_encrypted_extra_from_parameters(
                parameters, encrypted_extra, stored
            )
            # When deferred, the call above only validates, so errors look the
            # same as for other requests.
            if not defer_to_stored and form_encrypted_extra != encrypted_extra:
                self._check_form_secrets(engine_spec, form_encrypted_extra, stored)
                encrypted_extra = form_encrypted_extra
                data["masked_encrypted_extra"] = json.dumps(encrypted_extra)
        return encrypted_extra, carry_parameters

    @validates_schema
    def validate_embedded_credentials(
        self, data: dict[str, Any], **kwargs: Any
    ) -> None:
        """
        Hold embedded guest credentials to the rules under which they apply.

        The connection is judged as the save would leave it: the payload applied
        over the stored row. A payload that carries Secure Extra replaces the stored
        one, credential included; one that changes impersonation without it keeps
        the stored credential attached, so that credential is held to the same
        OAuth2-and-impersonation rule as an authored one.
        """
        if not (
            is_feature_enabled("EMBEDDED_CREDENTIAL_FALLBACK")
            and is_feature_enabled("EMBEDDED_SUPERSET")
        ):
            self._refuse_embedded_credentials_while_disabled(data)
            return

        stored = self._stored_database()
        if "masked_encrypted_extra" in data:
            encrypted_extra = _json_object(data["masked_encrypted_extra"])
            from_stored = False
        elif stored is not None and "impersonate_user" in data:
            encrypted_extra = _json_object(stored.encrypted_extra)
            from_stored = True
        else:
            return

        if EMBEDDED_CREDENTIALS_KEY not in encrypted_extra:
            return

        engine_spec = BaseEngineSpec
        if sqlalchemy_uri := data.get("sqlalchemy_uri"):
            engine_spec = Database(sqlalchemy_uri=sqlalchemy_uri).db_engine_spec
        elif stored:
            engine_spec = stored.db_engine_spec

        # A stored credential was validated when it was saved; only the edit that
        # would strand it is in question here.
        self._refuse_unusable_credentials(
            encrypted_extra, stored, engine_spec, authored=not from_stored
        )

        impersonate_user = data.get(
            "impersonate_user", stored.impersonate_user if stored else False
        )
        if not embedded_credentials_stranded(
            engine_spec, encrypted_extra, impersonate_user
        ):
            return
        # A stored credential is also stranded by a blank stored OAuth2 client, with
        # impersonation left on; only turning impersonation off is this field's fault.
        if from_stored and not impersonate_user:
            raise ValidationError(
                _(
                    "This connection stores embedded guest credentials, "
                    'which only apply with "Impersonate logged in user" '
                    "turned on. Clear the embedded credentials before "
                    "turning impersonation off."
                ),
                field_name="impersonate_user",
            )
        raise ValidationError(
            _(
                "Embedded guest credentials only apply to connections that "
                'use OAuth2 with "Impersonate logged in user" turned on. '
                "Configure OAuth2 client information and turn on "
                "impersonation, or clear the embedded credentials."
            ),
            field_name="masked_encrypted_extra",
        )

    def _refuse_unusable_credentials(
        self,
        encrypted_extra: dict[str, Any],
        stored: Database | None,
        engine_spec: type[BaseEngineSpec],
        *,
        authored: bool,
    ) -> None:
        """
        Refuse a credential the engine can't use: incomplete, masking a secret
        nothing stores, or a key pair that doesn't decode with its passphrase.
        """
        credentials = encrypted_extra[EMBEDDED_CREDENTIALS_KEY]
        if authored and embedded_credentials_incomplete(
            credentials,
            engine_spec.validate_embedded_credentials,
            accept_json_string=False,
        ):
            raise ValidationError(
                _(
                    "Embedded guest credentials are invalid or incomplete. Provide "
                    "all required fields or clear them to leave embedded viewers "
                    "unconfigured."
                ),
                field_name="masked_encrypted_extra",
            )

        self._refuse_unbacked_credential_masks(stored, encrypted_extra, engine_spec)
        if authored and (
            message := embedded_credentials_error(
                engine_spec, credentials, stored.encrypted_extra if stored else None
            )
        ):
            raise ValidationError(message, field_name="masked_encrypted_extra")

    def _refuse_unbacked_credential_masks(
        self,
        stored: Database | None,
        encrypted_extra: dict[str, Any],
        engine_spec: type[BaseEngineSpec],
    ) -> None:
        """
        Refuse a masked credential secret with no stored secret behind it.

        A mask only stands in for a secret the connection has stored. Anywhere else
        `unmask_encrypted_extra` keeps it and saves it as the credential.
        """
        if self.masks_need_stored_secret and any(
            field.startswith(f"$.{EMBEDDED_CREDENTIALS_KEY}.")
            for field in json.unrevealable_masked_fields(
                json.loads(stored.encrypted_extra)
                if stored and stored.encrypted_extra
                else None,
                encrypted_extra,
                engine_spec.encrypted_extra_sensitive_field_paths(),
            )
        ):
            raise ValidationError(
                _(
                    "Embedded guest credentials are invalid or incomplete. Provide "
                    "all required fields or clear them to leave embedded viewers "
                    "unconfigured."
                ),
                field_name="masked_encrypted_extra",
            )

    def _stored_database(self) -> Database | None:
        """The connection an update applies to; ``None`` when creating one."""
        if self.database_id is None:
            return None
        return db.session.get(Database, self.database_id)

    def _stored_connection(self, data: dict[str, Any]) -> Database | None:
        """The saved connection the request applies to, if any."""
        return self._stored_database()

    def _stored_encrypted_extra(self, data: dict[str, Any]) -> dict[str, Any] | None:
        """The settings saved for that connection."""
        stored = self._stored_connection(data)
        try:
            settings = json.loads(stored.encrypted_extra) if stored else None
        except (TypeError, json.JSONDecodeError):
            return None
        return settings if isinstance(settings, dict) else None

    def _check_form_secrets(
        self,
        engine_spec: type[BaseEngineSpec],
        encrypted_extra: dict[str, Any],
        stored: dict[str, Any] | None,
    ) -> None:
        """Reject masks standing in for secrets the connection has not stored."""
        if not self.masks_need_stored_secret:
            return
        if masked_fields := json.unrevealable_masked_fields(
            stored,
            encrypted_extra,
            engine_spec.encrypted_extra_sensitive_field_paths(),
        ):
            labels = engine_spec.encrypted_extra_sensitive_fields
            raise ValidationError(
                {
                    "masked_encrypted_extra": [
                        f"Must provide value for masked_encrypted_extra field: {field}"
                        + (
                            f" ({labels[field]})"
                            if isinstance(labels, dict) and field in labels
                            else ""
                        )
                        for field in masked_fields
                    ]
                }
            )

    def _refuse_embedded_credentials_while_disabled(self, data: dict[str, Any]) -> None:
        """
        Refuse a new or changed credential while the fallback is off.

        Nothing validates a credential while the fallback is off, and one saved then
        goes live, unchecked, the moment the fallback is turned on. A stored
        credential is left as it is, so it works again when the fallback returns:
        re-saving it unchanged (masked secrets included) is accepted, and so is
        clearing it.
        """
        if not self.saves_connection or not data.get("masked_encrypted_extra"):
            return

        submitted = data["masked_encrypted_extra"]
        credentials = _json_object(submitted).get(EMBEDDED_CREDENTIALS_KEY)
        if not embedded_credentials_present(credentials):
            return

        stored = self._stored_database()
        if stored is not None and stored.encrypted_extra:
            stored_extra = _json_object(stored.encrypted_extra)
            # The update command reveals masked secrets the same way.
            revealed = _json_object(
                stored.db_engine_spec.unmask_encrypted_extra(
                    stored.encrypted_extra, submitted
                )
            )
            if revealed.get(EMBEDDED_CREDENTIALS_KEY) == stored_extra.get(
                EMBEDDED_CREDENTIALS_KEY
            ):
                return

        raise ValidationError(
            _(
                "Embedded guest credentials can't be added or changed while the "
                "embedded credential fallback is turned off. Leave the stored "
                "credentials unchanged or clear them."
            ),
            field_name="masked_encrypted_extra",
        )


def embedded_credentials_stranded(
    engine_spec: type[BaseEngineSpec],
    encrypted_extra: dict[str, Any],
    impersonate_user: bool,
) -> bool:
    """
    Would a credential sit on a connection where it can never apply?

    A credential only applies to a per-user OAuth2 connection with impersonation
    on (`Database.embedded_fallback_applies`). Anywhere else it would save and
    silently do nothing -- or, with impersonation off, leave every viewer on the
    connection's own account while the setting reads as configured -- so it is
    refused rather than stored. Engines without the fallback, and cleared
    credentials, are inert and never stranded.
    """
    if not engine_spec.supports_embedded_credential_fallback:
        return False
    credentials = encrypted_extra.get(EMBEDDED_CREDENTIALS_KEY)
    if engine_spec.validate_embedded_credentials(credentials) is None:
        return False

    client_info = encrypted_extra.get("oauth2_client_info")
    has_oauth2_client = oauth2_client_info_configured(client_info) or (
        engine_spec.supports_oauth2
        and engine_spec.engine_name in current_app.config["DATABASE_OAUTH2_CLIENTS"]
    )
    return not (impersonate_user and has_oauth2_client)


def _json_object(value: str | None) -> dict[str, Any]:
    """
    Parse a stored or submitted ``encrypted_extra``; anything else is empty.

    Valid JSON that is not an object (``null``, ``[1]``) carries no credential, and
    the field validator reports malformed submissions on its own.
    """
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def rename_encrypted_extra(
    self: Schema,
    data: dict[str, Any],
    **kwargs: Any,
) -> dict[str, Any]:
    """
    Rename ``encrypted_extra`` to ``masked_encrypted_extra``.

    PR #21248 changed the database schema for security reasons. This pre-loader keeps
    Superset backwards compatible with older clients.
    """
    if isinstance(data, dict) and "encrypted_extra" in data:
        data["masked_encrypted_extra"] = data.pop("encrypted_extra")
    return data


class DatabaseValidateParametersSchema(Schema):
    class Meta:  # pylint: disable=too-few-public-methods
        unknown = EXCLUDE

    rename_encrypted_extra = pre_load(rename_encrypted_extra)

    id = fields.Integer(
        allow_none=True, metadata={"description": "Database ID (for updates)"}
    )
    engine = fields.String(
        required=True, metadata={"description": "SQLAlchemy engine to use"}
    )
    driver = fields.String(
        allow_none=True, metadata={"description": "SQLAlchemy driver to use"}
    )
    parameters = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(allow_none=True),
        metadata={"description": "DB-specific parameters for configuration"},
    )
    catalog = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(allow_none=True),
        metadata={
            "description": "Gsheets specific column for managing label to sheet urls"
        },
    )
    database_name = fields.String(
        metadata={"description": database_name_description},
        allow_none=True,
        validate=Length(1, 250),
    )
    impersonate_user = fields.Boolean(
        metadata={"description": impersonate_user_description}
    )
    extra = fields.String(
        metadata={"description": extra_description}, validate=extra_validator
    )
    masked_encrypted_extra = fields.String(
        metadata={"description": encrypted_extra_description},
        # The command validates the effective credential after applying form edits.
        validate=encrypted_extra_validator,
        allow_none=True,
    )
    server_cert = fields.String(
        metadata={"description": server_cert_description},
        allow_none=True,
        validate=server_cert_validator,
    )
    configuration_method = fields.Enum(
        ConfigurationMethod,
        by_value=True,
        required=True,
        metadata={"description": configuration_method_description},
    )
    ssh_tunnel = fields.Nested("DatabaseSSHTunnelValidation", allow_none=True)


class DatabaseSSHTunnelValidation(Schema):
    """SSH Tunnel schema for validation.

    Allows partial data without strict authentication requirements.
    """

    id = fields.Integer(
        allow_none=True, metadata={"description": "SSH Tunnel ID (for updates)"}
    )
    server_address = fields.String(allow_none=True)
    server_port = fields.Integer(allow_none=True)
    username = fields.String(allow_none=True)
    password = fields.String(required=False, allow_none=True)
    private_key = fields.String(required=False, allow_none=True)
    private_key_password = fields.String(required=False, allow_none=True)
    # Databases with host-key verification configured include this field in
    # their ``ssh_tunnel`` payload; without it the validate endpoint would
    # reject them with an unknown-field error before validation runs.
    server_host_key = fields.String(required=False, allow_none=True)


class DatabaseSSHTunnel(Schema):
    id = fields.Integer(
        allow_none=True, metadata={"description": "SSH Tunnel ID (for updates)"}
    )
    # Restrict the SSH tunnel host to a plausible hostname / IP literal. This
    # rejects values carrying URL structure, whitespace, or path separators —
    # defense in depth against using the tunnel host as an SSRF vector.
    server_address = fields.String(
        validate=[
            Length(min=1, max=256),
            Regexp(
                r"^[A-Za-z0-9._:\-\[\]]+$",
                error=(
                    "server_address must be a valid hostname or IP address "
                    "(letters, digits, and '.', '_', '-', ':', '[', ']' only)"
                ),
            ),
        ]
    )
    server_port = fields.Integer()
    username = fields.String()

    # Basic Authentication
    # Credential fields are load-only: accepted on input but never serialized
    # back in responses. Response paths that surface a masked placeholder do so
    # explicitly (see SSHTunnel.data and mask_password_info).
    password = fields.String(required=False, load_only=True)

    # password protected private key authentication
    private_key = fields.String(required=False, load_only=True)
    private_key_password = fields.String(required=False, load_only=True)

    # Optional expected SSH server host key in authorized-key form
    # (e.g. "ssh-rsa AAAA...", "ssh-ed25519 AAAA..."). When set, the SSH server's
    # presented host key is verified against it before the tunnel is opened. This is
    # a public key, so it is not sensitive and is not masked.
    server_host_key = fields.String(
        required=False,
        allow_none=True,
        metadata={
            "description": (
                "Expected SSH server host key in authorized-key form "
                "(e.g. 'ssh-ed25519 AAAA...'). When set, the server's host key is "
                "verified against it before the tunnel is opened."
            )
        },
    )

    @validates_schema
    def validate_authentication(self, data: dict[str, Any], **kwargs: Any) -> None:
        errors: dict[str, str] = {}

        private_key: str | None = data.get("private_key")
        password: str | None = data.get("password")
        private_key_password: str | None = data.get("private_key_password")

        if not private_key and not password:
            errors["password"] = "Either password or private_key is required"  # noqa: S105
        if private_key_password and private_key is None:
            errors["private_key"] = (
                "private_key is required when private_key_password is provided"
            )

        if errors:
            raise ValidationError(errors)


class DatabasePostSchema(DatabaseParametersSchemaMixin, Schema):
    saves_connection = True

    class Meta:  # pylint: disable=too-few-public-methods
        unknown = EXCLUDE

    rename_encrypted_extra = pre_load(rename_encrypted_extra)

    database_name = fields.String(
        metadata={"description": database_name_description},
        required=True,
        validate=Length(1, 250),
    )
    cache_timeout = fields.Integer(
        metadata={"description": cache_timeout_description},
        allow_none=True,
        validate=Range(min=-1),
    )
    expose_in_sqllab = fields.Boolean(
        metadata={"description": expose_in_sqllab_description}
    )
    allow_run_async = fields.Boolean(
        metadata={"description": allow_run_async_description}
    )
    allow_file_upload = fields.Boolean(
        metadata={"description": allow_file_upload_description}
    )
    allow_ctas = fields.Boolean(metadata={"description": allow_ctas_description})
    allow_cvas = fields.Boolean(metadata={"description": allow_cvas_description})
    allow_dml = fields.Boolean(metadata={"description": allow_dml_description})
    force_ctas_schema = fields.String(
        metadata={"description": force_ctas_schema_description},
        allow_none=True,
        validate=Length(0, 250),
    )
    impersonate_user = fields.Boolean(
        metadata={"description": impersonate_user_description}
    )
    masked_encrypted_extra = fields.String(
        metadata={"description": encrypted_extra_description},
        validate=encrypted_extra_validator,
        allow_none=True,
    )
    extra = fields.String(
        metadata={"description": extra_description}, validate=extra_validator
    )
    server_cert = fields.String(
        metadata={"description": server_cert_description},
        allow_none=True,
        validate=server_cert_validator,
    )
    sqlalchemy_uri = fields.String(
        metadata={"description": sqlalchemy_uri_description},
        validate=[Length(1, 1024), sqlalchemy_uri_validator],
    )
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    external_url = fields.String(allow_none=True)
    uuid = fields.String(required=False)
    ssh_tunnel = fields.Nested(DatabaseSSHTunnel, allow_none=True)


class DatabasePutSchema(DatabaseParametersSchemaMixin, Schema):
    saves_connection = True

    def __init__(self, *, database_id: int | None = None, **kwargs: Any) -> None:
        """Keep the existing connection identity for updates without a URI."""
        super().__init__(**kwargs)
        self.database_id = database_id

    class Meta:  # pylint: disable=too-few-public-methods
        unknown = EXCLUDE

    carry_auth_parameters = True

    rename_encrypted_extra = pre_load(rename_encrypted_extra)

    database_name = fields.String(
        metadata={"description": database_name_description},
        allow_none=True,
        validate=Length(1, 250),
    )
    cache_timeout = fields.Integer(
        metadata={"description": cache_timeout_description},
        allow_none=True,
        validate=Range(min=-1),
    )
    expose_in_sqllab = fields.Boolean(
        metadata={"description": expose_in_sqllab_description}
    )
    allow_run_async = fields.Boolean(
        metadata={"description": allow_run_async_description}
    )
    allow_file_upload = fields.Boolean(
        metadata={"description": allow_file_upload_description}
    )
    allow_ctas = fields.Boolean(metadata={"description": allow_ctas_description})
    allow_cvas = fields.Boolean(metadata={"description": allow_cvas_description})
    allow_dml = fields.Boolean(metadata={"description": allow_dml_description})
    force_ctas_schema = fields.String(
        metadata={"description": force_ctas_schema_description},
        allow_none=True,
        validate=Length(0, 250),
    )
    impersonate_user = fields.Boolean(
        metadata={"description": impersonate_user_description}
    )
    masked_encrypted_extra = fields.String(
        metadata={"description": encrypted_extra_description},
        allow_none=True,
        validate=encrypted_extra_validator,
    )
    extra = fields.String(
        metadata={"description": extra_description}, validate=extra_validator
    )
    server_cert = fields.String(
        metadata={"description": server_cert_description},
        allow_none=True,
        validate=server_cert_validator,
    )
    sqlalchemy_uri = fields.String(
        metadata={"description": sqlalchemy_uri_description},
        validate=[Length(0, 1024), sqlalchemy_uri_validator],
    )
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    external_url = fields.String(allow_none=True)
    ssh_tunnel = fields.Nested(DatabaseSSHTunnel, allow_none=True)
    uuid = fields.String(required=False)


class DatabaseTestConnectionSchema(DatabaseParametersSchemaMixin, Schema):
    # Saves nothing, and `TestConnectionDatabaseCommand` finds the connection by name
    # to unmask, which this schema has no `database_id` to do.
    masks_need_stored_secret = False
    carry_auth_parameters = True

    def _stored_connection(self, data: dict[str, Any]) -> Database | None:
        """Tests apply to the saved connection of that name, as the command finds it."""
        if not (database_name := data.get("database_name")):
            return None
        return db.session.query(Database).filter_by(database_name=database_name).first()

    rename_encrypted_extra = pre_load(rename_encrypted_extra)

    database_name = fields.String(
        metadata={"description": database_name_description},
        allow_none=True,
        validate=Length(1, 250),
    )
    impersonate_user = fields.Boolean(
        metadata={"description": impersonate_user_description}
    )
    extra = fields.String(
        metadata={"description": extra_description}, validate=extra_validator
    )
    masked_encrypted_extra = fields.String(
        metadata={"description": encrypted_extra_description},
        validate=encrypted_extra_validator,
        allow_none=True,
    )
    server_cert = fields.String(
        metadata={"description": server_cert_description},
        allow_none=True,
        validate=server_cert_validator,
    )
    sqlalchemy_uri = fields.String(
        metadata={"description": sqlalchemy_uri_description},
        validate=[Length(1, 1024), sqlalchemy_uri_validator],
    )

    ssh_tunnel = fields.Nested(DatabaseSSHTunnel, allow_none=True)


class TableMetadataOptionsResponse(TypedDict):
    deferrable: bool
    initially: bool
    match: bool
    ondelete: bool
    onupdate: bool


class TableMetadataColumnsResponse(TypedDict, total=False):
    keys: list[str]
    longType: str
    name: str
    type: str
    duplicates_constraint: str | None
    comment: str | None


class TableMetadataForeignKeysIndexesResponse(TypedDict):
    column_names: list[str]
    name: str
    options: TableMetadataOptionsResponse
    referred_columns: list[str]
    referred_schema: str
    referred_table: str
    type: str


class TableMetadataPrimaryKeyResponse(TypedDict):
    column_names: list[str]
    name: str
    type: str


class TableMetadataResponse(TypedDict):
    name: str
    columns: list[TableMetadataColumnsResponse]
    foreignKeys: list[TableMetadataForeignKeysIndexesResponse]
    indexes: list[TableMetadataForeignKeysIndexesResponse]
    primaryKey: TableMetadataPrimaryKeyResponse
    selectStar: str
    comment: str | None


class TableMetadataOptionsResponseSchema(Schema):
    deferrable = fields.Bool()
    initially = fields.Bool()
    match = fields.Bool()
    ondelete = fields.Bool()
    onupdate = fields.Bool()


class TableMetadataColumnsResponseSchema(Schema):
    keys = fields.List(fields.String(), metadata={"description": ""})
    longType = fields.String(  # noqa: N815
        metadata={"description": "The actual backend long type for the column"}
    )
    name = fields.String(metadata={"description": "The column name"})
    type = fields.String(metadata={"description": "The column type"})
    duplicates_constraint = fields.String(required=False)


class TableMetadataForeignKeysIndexesResponseSchema(Schema):
    column_names = fields.List(
        fields.String(
            metadata={
                "description": "A list of column names that compose the foreign key or "
                " index"
            }
        )
    )
    name = fields.String(
        metadata={"description": "The name of the foreign key or index"}
    )
    options = fields.Nested(TableMetadataOptionsResponseSchema)
    referred_columns = fields.List(fields.String())
    referred_schema = fields.String()
    referred_table = fields.String()
    type = fields.String()


class TableMetadataPrimaryKeyResponseSchema(Schema):
    column_names = fields.List(
        fields.String(
            metadata={
                "description": "A list of column names that compose the primary key"
            }
        )
    )
    name = fields.String(metadata={"description": "The primary key index name"})
    type = fields.String()


class TableMetadataResponseSchema(Schema):
    name = fields.String(metadata={"description": "The name of the table"})
    columns = fields.List(
        fields.Nested(TableMetadataColumnsResponseSchema),
        metadata={"description": "A list of columns and their metadata"},
    )
    foreignKeys = fields.List(  # noqa: N815
        fields.Nested(TableMetadataForeignKeysIndexesResponseSchema),
        metadata={"description": "A list of foreign keys and their metadata"},
    )
    indexes = fields.List(
        fields.Nested(TableMetadataForeignKeysIndexesResponseSchema),
        metadata={"description": "A list of indexes and their metadata"},
    )
    primaryKey = fields.Nested(  # noqa: N815
        TableMetadataPrimaryKeyResponseSchema,
        metadata={"description": "Primary keys metadata"},
    )
    selectStar = fields.String(metadata={"description": "SQL select star"})  # noqa: N815


class TableExtraMetadataResponseSchema(Schema):
    metadata = fields.Dict()
    partitions = fields.Dict()
    clustering = fields.Dict()


class SelectStarResponseSchema(Schema):
    result = fields.String(metadata={"description": "SQL select star"})


class SchemasResponseSchema(Schema):
    result = fields.List(
        fields.String(metadata={"description": "A database schema name"})
    )


class CatalogsResponseSchema(Schema):
    result = fields.List(
        fields.String(metadata={"description": "A database catalog name"})
    )


class EncryptedExtraHintSchema(Schema):
    path = fields.String(
        required=True,
        metadata={"description": "JSONPath of the masked field"},
    )
    label = fields.String(
        required=True,
        metadata={"description": "Human readable name of the masked field"},
    )
    suffix = fields.String(
        allow_none=True,
        metadata={
            "description": "Last characters of the stored value (of the base64 "
            "body for a PEM key), null when the value is too short to reveal any"
        },
    )
    expires_at = fields.DateTime(
        allow_none=True,
        metadata={
            "description": "When the stored JWT expires, from its exp claim, in "
            "UTC; null when the value is not a JWT with an exp claim"
        },
    )
    expired = fields.Boolean(
        allow_none=True,
        metadata={
            "description": "Whether the stored JWT has expired; null when "
            "expires_at is null"
        },
    )


class EncryptedExtraHintsResponseSchema(Schema):
    result = fields.List(fields.Nested(EncryptedExtraHintSchema))


class DatabaseTablesResponse(Schema):
    extra = fields.Dict(
        metadata={"description": "Extra data used to specify column metadata"}
    )
    type = fields.String(metadata={"description": "table or view"})
    value = fields.String(metadata={"description": "The table or view name"})


class ValidateSQLRequest(Schema):
    sql = fields.String(
        required=True, metadata={"description": "SQL statement to validate"}
    )
    catalog = fields.String(required=False, allow_none=True)
    schema = fields.String(required=False, allow_none=True)
    template_params = fields.Dict(required=False, allow_none=True)


class ValidateSQLResponse(Schema):
    line_number = fields.Integer()
    start_column = fields.Integer()
    end_column = fields.Integer()
    message = fields.String()


class DatabaseRelatedChart(Schema):
    id = fields.Integer()
    slice_name = fields.String()
    viz_type = fields.String()


class DatabaseRelatedDashboard(Schema):
    id = fields.Integer()
    json_metadata = fields.Dict()
    slug = fields.String()
    title = fields.String()


class DatabaseRelatedCharts(Schema):
    count = fields.Integer(metadata={"description": "Chart count"})
    result = fields.List(
        fields.Nested(DatabaseRelatedChart),
        metadata={"description": "A list of dashboards"},
    )


class DatabaseRelatedDashboards(Schema):
    count = fields.Integer(metadata={"description": "Dashboard count"})
    result = fields.List(
        fields.Nested(DatabaseRelatedDashboard),
        metadata={"description": "A list of dashboards"},
    )


class DatabaseRelatedDataset(Schema):
    id = fields.Integer()
    table_name = fields.String()
    schema = fields.String()


class DatabaseRelatedDatasets(Schema):
    count = fields.Integer(metadata={"description": "Dataset count"})
    result = fields.List(
        fields.Nested(DatabaseRelatedDataset),
        metadata={"description": "A list of datasets"},
    )


class DatabaseRelatedSavedQueries(Schema):
    count = fields.Integer(
        metadata={"description": "Saved queries deleted along with the database"}
    )


class DatabaseRelatedObjectsResponse(Schema):
    charts = fields.Nested(DatabaseRelatedCharts)
    dashboards = fields.Nested(DatabaseRelatedDashboards)
    datasets = fields.Nested(DatabaseRelatedDatasets)
    saved_queries = fields.Nested(DatabaseRelatedSavedQueries)


class DatabaseFunctionNamesResponse(Schema):
    function_names = fields.List(fields.String())


class ImportV1DatabaseExtraSchema(Schema):
    @pre_load
    def fix_schemas_allowed_for_csv_upload(  # pylint: disable=invalid-name
        self, data: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        """
        Fixes for ``schemas_allowed_for_csv_upload``.
        """
        # Fix for https://github.com/apache/superset/pull/16756, which temporarily
        # changed the V1 schema. We need to support exports made after that PR and
        # before this PR.
        if "schemas_allowed_for_file_upload" in data:
            data["schemas_allowed_for_csv_upload"] = data.pop(
                "schemas_allowed_for_file_upload"
            )

        # Fix ``schemas_allowed_for_csv_upload`` being a string.
        # Due to a bug in the database modal, some databases might have been
        # saved and exported with a string for ``schemas_allowed_for_csv_upload``.
        schemas_allowed_for_csv_upload = data.get("schemas_allowed_for_csv_upload")
        if isinstance(schemas_allowed_for_csv_upload, str):
            data["schemas_allowed_for_csv_upload"] = json.loads(
                schemas_allowed_for_csv_upload
            )

        return data

    metadata_params = fields.Dict(keys=fields.Str(), values=fields.Raw())
    engine_params = fields.Dict(keys=fields.Str(), values=fields.Raw())
    metadata_cache_timeout = fields.Dict(
        keys=fields.Str(),
        values=fields.Integer(validate=Range(min=0)),
    )
    schemas_allowed_for_csv_upload = fields.List(fields.String())
    cost_estimate_enabled = fields.Boolean()
    allows_virtual_table_explore = fields.Boolean(required=False)
    cancel_query_on_windows_unload = fields.Boolean(required=False)
    disable_data_preview = fields.Boolean(required=False)
    disable_drill_to_detail = fields.Boolean(required=False)
    disable_sampling_read_limit_override = fields.Boolean(required=False)
    allow_multi_catalog = fields.Boolean(required=False)
    per_user_caching = fields.Boolean(required=False)
    version = fields.String(required=False, allow_none=True)
    schema_options = fields.Dict(keys=fields.Str(), values=fields.Raw())
    # Set by the b8f3a2c91d64 migration on converted Databricks connections, so
    # exports of those connections carry it.
    migrated_from_databricks_connector_uri = fields.Boolean(required=False)


# The field naming who a Secure Extra block's secrets belong to.
SECURE_EXTRA_IDENTITY_FIELDS = {
    "oauth2_client_info": "id",
    "embedded_credentials": "username",
}


def _stored_secrets_for_identity(
    stored: dict[str, Any], incoming: dict[str, Any]
) -> dict[str, Any]:
    """
    Return ``stored`` without the blocks ``incoming`` assigns to someone else.

    Two instances can share a connection's UUID and URI but not its OAuth2 client
    or embedded user. Revealing one's stored secret into a bundle naming the other's
    client or user would pair them, and that login fails for everyone on the
    connection, so the secret has to be asked for instead.

    An OAuth2 client block whose endpoints differ is dropped too, matching
    ``oauth2_endpoint_rebind_unsafe`` in the update and import commands, so
    the client secret is asked for rather than refused later.
    """
    kept = dict(stored)
    for block, identity_field in SECURE_EXTRA_IDENTITY_FIELDS.items():
        stored_block = stored.get(block)
        incoming_block = incoming.get(block)
        if not isinstance(stored_block, dict) or not isinstance(incoming_block, dict):
            continue
        identity_changed: bool = identity_field in incoming_block and incoming_block[
            identity_field
        ] != stored_block.get(identity_field)
        endpoint_changed: bool = (
            block == "oauth2_client_info"
            and bool(stored_block.get("secret"))
            and any(
                incoming_block.get(field) != stored_block.get(field)
                for field in OAUTH2_ENDPOINT_FIELDS
            )
        )
        if identity_changed or endpoint_changed:
            del kept[block]
    return kept


class ImportV1DatabaseSchema(Schema):
    @pre_load
    def fix_allow_csv_upload(
        self, data: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        """
        Fix for ``allow_csv_upload`` .
        """
        # Fix for https://github.com/apache/superset/pull/16756, which temporarily
        # changed the V1 schema. We need to support exports made after that PR and
        # before this PR.
        if "allow_file_upload" in data:
            data["allow_csv_upload"] = data.pop("allow_file_upload")

        return data

    def __init__(self, *args: Any, overwrites_existing: bool = True, **kwargs: Any):
        """
        :param overwrites_existing: whether the import can overwrite a database
            that already exists. Dashboard, chart, dataset and query imports
            reuse it -- its masked secrets are never applied, so there is nothing
            to ask for (an overwrite that still needs one is refused by
            ``import_database``).
        """
        super().__init__(*args, **kwargs)
        self.overwrites_existing = overwrites_existing

    database_name = fields.String(required=True)
    sqlalchemy_uri = fields.String(required=True)
    password = fields.String(allow_none=True)
    encrypted_extra = fields.String(allow_none=True, validate=encrypted_extra_validator)
    masked_encrypted_extra = fields.String(
        allow_none=False, validate=masked_encrypted_extra_validator
    )
    cache_timeout = fields.Integer(allow_none=True, validate=Range(min=-1))
    expose_in_sqllab = fields.Boolean()
    allow_run_async = fields.Boolean()
    allow_ctas = fields.Boolean()
    allow_cvas = fields.Boolean()
    allow_dml = fields.Boolean(required=False)
    allow_csv_upload = fields.Boolean()
    force_ctas_schema = fields.String(allow_none=True, validate=Length(0, 250))
    impersonate_user = fields.Boolean()
    extra = fields.Nested(ImportV1DatabaseExtraSchema)
    uuid = fields.UUID(required=True)
    version = fields.String(required=True)
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    external_url = fields.String(allow_none=True)
    ssh_tunnel = fields.Nested(DatabaseSSHTunnel, allow_none=True)
    configuration_method = fields.Enum(
        ConfigurationMethod,
        by_value=True,
        required=False,
        allow_none=True,
        load_default=ConfigurationMethod.SQLALCHEMY_FORM,
    )

    @validates_schema
    def validate_password(self, data: dict[str, Any], **kwargs: Any) -> None:
        """If sqlalchemy_uri has a masked password, password is required"""
        uuid = data["uuid"]
        existing = db.session.query(Database).filter_by(uuid=uuid).first()
        if existing:
            return

        uri = data["sqlalchemy_uri"]
        password = make_url_safe(uri).password
        if password == PASSWORD_MASK and data.get("password") is None:
            raise ValidationError("Must provide a password for the database")

    @validates_schema
    def validate_ssh_tunnel_credentials(  # noqa: C901
        self, data: dict[str, Any], **kwargs: Any
    ) -> None:
        """If ssh_tunnel has a masked credentials, credentials are required"""
        uuid = data["uuid"]
        existing = db.session.query(Database).filter_by(uuid=uuid).first()
        if existing:
            return

        # Our DB has a ssh_tunnel in it
        if ssh_tunnel := data.get("ssh_tunnel"):
            # Login methods are (only one from these options):
            # 1. password
            # 2. private_key + private_key_password
            # Based on the data passed we determine what info is required.
            # You cannot mix the credentials from both methods.
            if not is_feature_enabled("SSH_TUNNELING"):
                # You are trying to import a Database with SSH Tunnel
                # But the Feature Flag is not enabled.
                raise SSHTunnelingNotEnabledError()
            password = ssh_tunnel.get("password")
            private_key = ssh_tunnel.get("private_key")
            private_key_password = ssh_tunnel.get("private_key_password")
            if password is not None:
                # Login method #1 (Password)
                if private_key is not None or private_key_password is not None:
                    # You cannot have a mix of login methods
                    raise SSHTunnelInvalidCredentials()
                if password == PASSWORD_MASK:
                    raise ValidationError("Must provide a password for the ssh tunnel")
            if password is None:
                # If the SSH Tunnel we're importing has no password then it must
                # have a private_key + private_key_password combination
                if private_key is None and private_key_password is None:
                    # We have found nothing related to other credentials
                    raise SSHTunnelMissingCredentials()
                # We need to ask for the missing properties of our method # 2
                # Some times the property is just missing
                # or there're times where it's masked.
                # If both are masked, we need to return a list of errors
                # so the UI ask for both fields at the same time if needed
                exception_messages: list[str] = []
                if private_key is None or private_key == PASSWORD_MASK:
                    # If we get here we need to ask for the private key
                    exception_messages.append(
                        "Must provide a private key for the ssh tunnel"
                    )
                if (
                    private_key_password is None
                    or private_key_password == PASSWORD_MASK
                ):
                    # If we get here we need to ask for the private key password
                    exception_messages.append(
                        "Must provide a private key password for the ssh tunnel"
                    )
                if exception_messages:
                    # We can ask for just one field or both if masked, if both
                    # are empty, SSHTunnelMissingCredentials was already raised
                    raise ValidationError(exception_messages)
        return

    @validates_schema
    def validate_masked_encrypted_extra(
        self, data: dict[str, Any], **kwargs: Any
    ) -> None:
        if "masked_encrypted_extra" not in data:
            return

        if "encrypted_extra" in data:
            raise ValidationError(
                "File contains both `encrypted_extra` and `masked_encrypted_extra`"
            )

        masked_encrypted_extra = json.loads(data["masked_encrypted_extra"])

        existing = db.session.query(Database).filter_by(uuid=data["uuid"]).first()
        # Mirrors `import_database`, which leaves the connection alone without
        # write access: a secret asked for here would never be applied.
        if existing and not (
            self.overwrites_existing
            and security_manager.can_access("can_write", "Database")
        ):
            return

        # The incoming URI decides the engine, and so which fields are secret: an
        # overwrite can change it, and the stored engine's paths would miss them.
        db_engine_spec = Database.get_db_engine_spec(
            make_url_safe(data["sqlalchemy_uri"])
        )

        if existing:
            # Existing DB: masked values are revealed from its stored
            # encrypted_extra in import_database(). Any the stored payload has no
            # value for -- e.g. a connection promoted without its OAuth2 client or
            # embedded credential -- would otherwise be stored as the mask itself,
            # so ask for those like a new DB. Nothing is revealed onto a
            # connection the import moves, so then ask for every masked value.
            # Nor onto a block naming another client or user: see
            # `_stored_secrets_for_identity`.
            masked_fields = json.unrevealable_masked_fields(
                _stored_secrets_for_identity(
                    json.loads(existing.encrypted_extra), masked_encrypted_extra
                )
                if existing.encrypted_extra
                and not import_connection_identity_changed(existing, data)
                else None,
                masked_encrypted_extra,
                db_engine_spec.encrypted_extra_sensitive_field_paths(),
            )
        else:
            # Check if any sensitive field is still masked
            masked_fields = get_masked_fields(
                masked_encrypted_extra,
                db_engine_spec.encrypted_extra_sensitive_field_paths(),
            )

        if masked_fields:
            encrypted_extra_fields = db_engine_spec.encrypted_extra_sensitive_fields
            labels = (
                encrypted_extra_fields
                if isinstance(encrypted_extra_fields, dict)
                else {}
            )
            raise ValidationError(
                {
                    "_schema": [
                        f"Must provide value for masked_encrypted_extra field: {field}"
                        + (f" ({labels[field]})" if field in labels else "")
                        for field in masked_fields
                    ]
                }
            )


class DatabaseSchemaAccessForFileUploadResponse(Schema):
    schemas = fields.List(
        fields.String(),
        metadata={
            "description": "The list of schemas allowed for the database to upload "
            "information"
        },
    )


class IdentifierQuoteSchema(Schema):
    start = fields.String(
        metadata={"description": "Character that opens a quoted identifier"}
    )
    end = fields.String(
        metadata={"description": "Character that closes a quoted identifier"}
    )
    escape_by_doubling = fields.Boolean(
        metadata={
            "description": (
                "Whether an embedded closing-quote character is escaped by "
                "doubling it (True) or with a backslash escape (False, e.g. "
                "BigQuery's GoogleSQL backtick identifiers)"
            )
        }
    )


class EncryptedExtraExpirationSchema(Schema):
    expires_at = fields.DateTime(
        metadata={
            "description": "When the stored JWT expires, from its exp claim, in UTC"
        },
    )
    expired = fields.Boolean(
        metadata={"description": "Whether the stored JWT has expired"},
    )


class EngineInformationSchema(Schema):
    oauth2_enabled = fields.Boolean(
        metadata={"description": "OAuth2 authentication is enabled on this connection"}
    )
    supports_file_upload = fields.Boolean(
        metadata={"description": "Users can upload files to the database"}
    )
    disable_ssh_tunneling = fields.Boolean(
        metadata={"description": "SSH tunnel is not available to the database"}
    )
    supports_dynamic_catalog = fields.Boolean(
        metadata={
            "description": "The database supports multiple catalogs in a single connection"  # noqa: E501
        }
    )
    supports_oauth2 = fields.Boolean(
        metadata={"description": "The database supports OAuth2"}
    )
    supports_schemas = fields.Boolean(
        metadata={"description": "The database uses schemas to organize tables"}
    )
    supports_offset = fields.Boolean(
        metadata={
            "description": (
                "The database supports OFFSET in SQL queries. "
                "Engines like Elasticsearch SQL return False."
            )
        }
    )
    identifier_quote = fields.Nested(
        IdentifierQuoteSchema,
        metadata={
            "description": "Characters used to quote identifiers for this dialect"
        },
    )
    supports_partition_filter_mapping = fields.Boolean(
        metadata={
            "description": (
                "The dataset editor offers partition filter mapping on this "
                "database's datasets"
            )
        }
    )
    partition_value_transform_default = fields.String(
        allow_none=True,
        metadata={
            "description": (
                "Default partition value transform the dataset editor offers, "
                "or null for none"
            )
        },
    )
    encrypted_extra_sensitive_fields = fields.Dict(
        keys=fields.String(),
        values=fields.String(),
        metadata={
            "description": (
                "JSONPath of each sensitive encrypted_extra field and its label. "
                "On the database GET and on `available`: the engine's declared "
                "patterns. On `/connection`: the fields present in the stored "
                "encrypted_extra."
            )
        },
    )
    encrypted_extra_expirations = fields.Dict(
        keys=fields.String(),
        values=fields.Nested(EncryptedExtraExpirationSchema),
        metadata={
            "description": (
                "On `/connection` only: JSONPath of each stored sensitive "
                "encrypted_extra field holding a JWT with an exp claim, and when "
                "it expires. The signature is not verified."
            )
        },
    )


class DatabaseConnectionSchema(Schema):
    """
    Schema with database connection information.

    This is only for admins (who have ``can_create`` on ``Database``).
    """

    allow_ctas = fields.Boolean(metadata={"description": allow_ctas_description})
    allow_cvas = fields.Boolean(metadata={"description": allow_cvas_description})
    allow_dml = fields.Boolean(metadata={"description": allow_dml_description})
    allow_file_upload = fields.Boolean(
        metadata={"description": allow_file_upload_description}
    )
    allow_run_async = fields.Boolean(
        metadata={"description": allow_run_async_description}
    )
    backend = fields.String(
        allow_none=True, metadata={"description": "SQLAlchemy engine to use"}
    )
    cache_timeout = fields.Integer(
        metadata={"description": cache_timeout_description},
        allow_none=True,
        validate=Range(min=-1),
    )
    configuration_method = fields.String(
        metadata={"description": configuration_method_description},
    )
    database_name = fields.String(
        metadata={"description": database_name_description},
        allow_none=True,
        validate=Length(1, 250),
    )
    driver = fields.String(
        allow_none=True, metadata={"description": "SQLAlchemy driver to use"}
    )
    engine_information = fields.Nested(EngineInformationSchema)
    expose_in_sqllab = fields.Boolean(
        metadata={"description": expose_in_sqllab_description}
    )
    extra = fields.String(
        metadata={"description": extra_description}, validate=extra_validator
    )
    force_ctas_schema = fields.String(
        metadata={"description": force_ctas_schema_description},
        allow_none=True,
        validate=Length(0, 250),
    )
    id = fields.Integer(metadata={"description": "Database ID (for updates)"})
    impersonate_user = fields.Boolean(
        metadata={"description": impersonate_user_description}
    )
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    server_cert = fields.String(
        metadata={"description": server_cert_description},
        allow_none=True,
        validate=server_cert_validator,
    )
    uuid = fields.String(required=False)
    ssh_tunnel = fields.Nested(DatabaseSSHTunnel, allow_none=True)
    masked_encrypted_extra = fields.String(
        metadata={"description": encrypted_extra_description},
        validate=encrypted_extra_validator,
        allow_none=True,
    )
    parameters = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        metadata={"description": "DB-specific parameters for configuration"},
    )
    parameters_schema = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        metadata={
            "description": (
                "JSONSchema for configuring the database by "
                "parameters instead of SQLAlchemy URI"
            ),
        },
    )
    sqlalchemy_uri = fields.String(
        metadata={"description": sqlalchemy_uri_description},
        validate=[Length(1, 1024), sqlalchemy_uri_validator],
    )


class DelimitedListField(fields.List):
    """
    Special marshmallow field for handling delimited lists.
    formData expects a string, so we need to deserialize it into a list.
    """

    def _deserialize(
        self, value: str, attr: Any, data: Any, **kwargs: Any
    ) -> list[Any]:
        try:
            values = value.split(",") if value else []
            return super()._deserialize(values, attr, data, **kwargs)
        except AttributeError as exc:
            raise ValidationError(
                f"{attr} is not a delimited list it has a non string value {value}."
            ) from exc


class BaseUploadFilePostSchemaMixin(Schema):
    @validates("file")
    def validate_file_extension(self, file: FileStorage, **kwargs: Any) -> None:
        allowed_extensions = current_app.config["ALLOWED_EXTENSIONS"]
        file_suffix = Path(file.filename).suffix
        if not file_suffix:
            raise ValidationError([_("File extension is not allowed.")])
        # Make case-insensitive comparison
        if file_suffix[1:].lower() not in [ext.lower() for ext in allowed_extensions]:
            raise ValidationError([_("File extension is not allowed.")])


class UploadPostSchema(BaseUploadFilePostSchemaMixin):
    type = fields.Enum(
        UploadFileType,
        required=True,
        by_value=True,
        metadata={"description": "File type to upload"},
    )
    already_exists = fields.String(
        load_default="fail",
        validate=OneOf(choices=("fail", "replace", "append")),
        metadata={
            "description": "What to do if the table already "
            "exists accepts: fail, replace, append"
        },
    )
    index_label = fields.String(
        metadata={"description": "Index label for index column."}
    )
    columns_read = DelimitedListField(
        fields.String(),
        metadata={"description": "A List of the column names that should be read"},
    )
    dataframe_index = fields.Boolean(
        metadata={"description": "Write dataframe index as a column."}
    )
    schema = fields.String(
        metadata={"description": "The schema to upload the data file to."}
    )
    table_name = fields.String(
        required=True,
        validate=[Length(min=1, max=10000)],
        allow_none=False,
        metadata={"description": "The name of the table to be created/appended"},
    )

    # ------------
    # CSV Schema
    # ------------
    file = fields.Raw(
        required=True,
        metadata={
            "description": "The file to upload",
            "type": "string",
            "format": "text/csv",
        },
    )
    delimiter = fields.String(
        metadata={
            "description": "[CSV only] The character used to separate values in the CSV"
            " file (e.g., a comma, semicolon, or tab)."
        }
    )
    column_data_types = fields.String(
        metadata={
            "description": "[CSV only] A dictionary with column names and "
            "their data types if you need to change "
            "the defaults. Example: {'user_id':'int'}. "
            "Check Python Pandas library for supported data types"
        }
    )
    day_first = fields.Boolean(
        metadata={
            "description": "[CSV only] DD/MM format dates, international and European"
            " format"
        }
    )
    skip_blank_lines = fields.Boolean(
        metadata={"description": "[CSV only] Skip blank lines in the CSV file."}
    )
    skip_initial_space = fields.Boolean(
        metadata={"description": "[CSV only] Skip spaces after delimiter."}
    )
    column_dates = DelimitedListField(
        fields.String(),
        metadata={
            "description": "[CSV and Excel only] A list of column names that should be "
            "parsed as dates. Example: date,timestamp"
        },
    )
    decimal_character = fields.String(
        metadata={
            "description": "[CSV and Excel only] Character to recognize as decimal"
            " point. Default is '.'"
        }
    )
    header_row = fields.Integer(
        metadata={
            "description": "[CSV and Excel only] Row containing the headers to use as"
            " column names (0 is first line of data). Leave empty if"
            " there is no header row."
        }
    )
    index_column = fields.String(
        metadata={
            "description": "[CSV and Excel only] Column to use as the row labels of the"
            " dataframe. Leave empty if no index column"
        }
    )
    null_values = DelimitedListField(
        fields.String(),
        metadata={
            "description": "[CSV and Excel only] A list of strings that should be "
            "treated as null. Examples: '' for empty strings, 'None',"
            " 'N/A', Warning: Hive database supports only a single value"
        },
    )
    rows_to_read = fields.Integer(
        metadata={
            "description": "[CSV and Excel only] Number of rows to read from the file. "
            "If None, reads all rows."
        },
        allow_none=True,
        validate=Range(min=1),
    )
    skip_rows = fields.Integer(
        metadata={
            "description": "[CSV and Excel only] Number of rows to skip at start"
            " of file."
        }
    )
    sheet_name = fields.String(
        metadata={
            "description": "[Excel only]] Strings used for sheet names "
            "(default is the first sheet)."
        }
    )

    @post_load
    def convert_column_data_types(
        self, data: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        if "column_data_types" in data and data["column_data_types"]:
            try:
                data["column_data_types"] = json.loads(data["column_data_types"])
            except json.JSONDecodeError as ex:
                raise ValidationError(
                    "Invalid JSON format for column_data_types"
                ) from ex
        return data

    @post_load
    def normalize_schema(self, data: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        """
        Treat empty and stringified-unset schema values as no schema.

        Broken clients stringify an unset schema into the multipart body as
        the exact strings ``undefined``/``null`` (JS ``String()`` semantics),
        so only those artifacts and empty/whitespace-only values are dropped,
        letting the upload command resolve the database's default schema
        instead (see #36305). Any other value — including a quoted schema
        actually named ``NULL``/``Undefined`` or an identifier with
        surrounding whitespace — reaches the upload command verbatim.
        """
        if (schema := data.get("schema")) is not None:
            if not schema.strip() or schema in ("undefined", "null"):
                data.pop("schema", None)
        return data


class UploadFileMetadataPostSchema(BaseUploadFilePostSchemaMixin):
    """
    Schema for Upload file metadata.
    """

    type = fields.Enum(
        UploadFileType,
        required=True,
        by_value=True,
        metadata={"description": "File type to upload"},
    )
    file = fields.Raw(
        required=True,
        metadata={
            "description": "The file to upload",
            "type": "string",
            "format": "binary",
        },
    )
    delimiter = fields.String(
        metadata={
            "description": "The character used to separate values in the CSV file"
            " (e.g., a comma, semicolon, or tab)."
        }
    )
    header_row = fields.Integer(
        metadata={
            "description": "Row containing the headers to use as column names"
            "(0 is first line of data). Leave empty if there is no header row."
        }
    )


class UploadFileMetadataItemSchema(Schema):
    sheet_name = fields.String(metadata={"description": "The name of the sheet"})
    column_names = fields.List(
        fields.String(),
        metadata={"description": "A list of columns names in the sheet"},
    )


class UploadFileMetadata(Schema):
    """
    Schema for upload file metadata response.
    """

    items = fields.List(fields.Nested(UploadFileMetadataItemSchema))


class OAuth2ProviderResponseSchema(Schema):
    """
    Schema for the payload sent on OAuth2 redirect.
    """

    code = fields.String(
        required=False,
        metadata={"description": "The authorization code returned by the provider"},
    )
    state = fields.String(
        required=False,
        metadata={"description": "The state parameter originally passed by the client"},
    )
    scope = fields.String(
        required=False,
        metadata={
            "description": "A space-separated list of scopes granted by the user"
        },
    )
    error = fields.String(
        required=False,
        metadata={
            "description": "In case of an error, this field contains the error code"
        },
    )
    error_description = fields.String(
        required=False,
        metadata={"description": "Additional description of the error"},
    )

    class Meta:  # pylint: disable=too-few-public-methods
        # Ignore unknown fields that might be sent by the OAuth2 provider
        unknown = EXCLUDE


class QualifiedTableSchema(Schema):
    """
    Schema for a qualified table reference.

    Catalog and schema can be omitted, to fallback to default values. Table name must be
    present.
    """

    name = fields.String(
        required=True,
        metadata={"description": "The table name"},
    )
    schema = fields.String(
        required=False,
        load_default=None,
        metadata={"description": "The table schema"},
    )
    catalog = fields.String(
        required=False,
        load_default=None,
        metadata={"description": "The table catalog"},
    )


class DatabaseOAuth2TokensDeleteSchema(Schema):
    """Require a nonempty list of credential IDs for selected deletion."""

    token_ids = fields.List(
        fields.Integer(strict=True, validate=Range(min=1)),
        required=True,
        validate=Length(min=1, max=100),
    )

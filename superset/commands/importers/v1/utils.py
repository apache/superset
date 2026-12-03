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
import lzma
import zlib
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, IO, Iterator, Optional, Type, Union
from zipfile import BadZipFile, ZipFile

import yaml
from flask import current_app
from marshmallow import fields, Schema, validate
from marshmallow.exceptions import ValidationError
from marshmallow.schema import SCHEMA
from sqlalchemy import and_, or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from werkzeug.datastructures import FileStorage

from superset import db
from superset.commands.importers.exceptions import (
    IncorrectFormatError,
    IncorrectVersionError,
)
from superset.databases.ssh_tunnel.models import SSHTunnel
from superset.databases.utils import make_url_safe
from superset.exceptions import SupersetException
from superset.extensions import feature_flag_manager
from superset.models.core import Database
from superset.models.dashboard import dashboard_slices
from superset.models.helpers import SKIP_VISIBILITY_FILTER_CLASSES
from superset.tags.models import Tag, TaggedObject
from superset.utils import json
from superset.utils.core import check_is_safe_zip
from superset.utils.decorators import transaction

METADATA_FILE_NAME = "metadata.yaml"
IMPORT_VERSION = "1.0.0"

logger = logging.getLogger(__name__)

# The message marshmallow reports for a key the schema does not declare
# (``unknown = RAISE``). Read from a schema instance so it tracks the installed
# marshmallow version instead of being hard-coded.
UNKNOWN_FIELD_MESSAGE: str = Schema().error_messages["unknown"]

ErrorPath = tuple[Union[str, int], ...]

# Key of the import validation error that lists every unknown field in the
# bundle (``<file>: <field path>``) when ``ignore_unknown_fields`` is not set.
# Per-file errors are keyed by bundle paths, which always contain a ``/``
# (``databases/x.yaml``) or are ``metadata.yaml``, so this key cannot collide
# with a file name.
UNKNOWN_FIELDS_KEY = "unknown_fields"


def split_unknown_field_errors(
    messages: Any,
    path: ErrorPath = (),
) -> tuple[list[ErrorPath], Any | None]:
    """
    Separate "Unknown field." errors from real errors in a marshmallow error dict.

    Walks ``messages`` (the ``ValidationError.messages`` of a ``Schema.load``)
    recursively. Nested schemas report their errors as nested dicts, and lists
    of nested schemas are keyed by the integer index of the failing item, e.g.
    ``{"columns": {3: {"foo": ["Unknown field."]}}}``.

    :param messages: the marshmallow error messages to split
    :param path: the path of ``messages`` within the loaded data
    :returns: ``(unknown_paths, remaining)``. ``unknown_paths`` lists the path
        of every key whose *only* error is the unknown-field message.
        ``remaining`` holds every other error in the same shape as
        ``messages``, or ``None`` when there are none. ``_schema`` entries
        (schema-level validator errors) are never treated as unknown fields,
        and a key that has the unknown-field message alongside another error
        is kept as a real error.
    """
    if not isinstance(messages, dict):
        return [], messages

    unknown_paths: list[ErrorPath] = []
    remaining: dict[Union[str, int], Any] = {}
    for key, value in messages.items():
        key_path = (*path, key)
        if key == SCHEMA:
            remaining[key] = value
        elif isinstance(value, dict):
            nested_unknown, nested_remaining = split_unknown_field_errors(
                value, key_path
            )
            unknown_paths.extend(nested_unknown)
            if nested_remaining is not None:
                remaining[key] = nested_remaining
        elif isinstance(value, list) and value == [UNKNOWN_FIELD_MESSAGE]:
            unknown_paths.append(key_path)
        else:
            remaining[key] = value

    return unknown_paths, remaining or None


def remove_paths(config: Any, paths: list[ErrorPath]) -> None:
    """
    Delete each of ``paths`` from ``config`` in place.

    Each path is a sequence of dict keys and list indices, as returned by
    :func:`split_unknown_field_errors`. A path that no longer exists (or that
    runs through a value that is not a container) is skipped. List items are
    only ever addressed by index to reach a nested dict, so removing a key
    never shifts the indices of the other paths.
    """
    for path in paths:
        if not path:
            continue
        parent = config
        for key in path[:-1]:
            try:
                parent = parent[key]
            except (KeyError, IndexError, TypeError):
                parent = None
                break
        if parent is None:
            continue
        try:
            del parent[path[-1]]
        except (KeyError, IndexError, TypeError):
            continue


def format_unknown_field(file_name: str, path: ErrorPath) -> str:
    """
    Describe an unknown field for the user, e.g. ``databases/x.yaml: extra.cluster``.
    """
    return f"{file_name}: {'.'.join(str(key) for key in path)}"


def _load_config_with_schema(  # pylint: disable=too-many-arguments
    schema: Schema,
    file_name: str,
    config: dict[str, Any],
    configs: dict[str, Any],
    *,
    ignore_unknown_fields: bool,
    warnings: list[str] | None,
    unknown_fields: list[str] | None = None,
) -> None:
    """
    Validate ``config`` against ``schema`` and store it in ``configs``.

    Raises ``ValidationError`` when the config is invalid. Unknown fields (keys
    the schema does not declare, typically from an export made by a different
    Superset version) are handled separately from real errors:

    - with ``ignore_unknown_fields``, they are removed from ``config`` in place
      and listed in ``warnings``; only the remaining real errors, if any, are
      raised.
    - without it, they are listed in ``unknown_fields`` and never raised as
      this file's error. A copy of the config without them is validated
      instead, so that its real errors, including the schema-level ones (e.g.
      a missing password) marshmallow skips while any field error exists, are
      reported in the same response. When the copy is valid, the original
      config is stored in ``configs`` so the caller's "already exists" check
      can still report on it; the caller must refuse to import while
      ``unknown_fields`` is not empty.

    Error paths are used instead of comparing raw keys with the schema because
    ``@pre_load`` hooks can rename legacy keys; marshmallow reports unknown
    keys after those hooks run, so only the keys nothing could rescue are
    removed. The config is cleaned in place because the raw dict, not the
    schema output, is what the importers consume.
    """
    try:
        schema.load(config)
    except ValidationError as ex:
        unknown_paths, real_errors = split_unknown_field_errors(ex.messages)
        if not unknown_paths:
            raise
        formatted = [format_unknown_field(file_name, path) for path in unknown_paths]

        if not ignore_unknown_fields:
            if unknown_fields is None:
                # The caller cannot report unknown fields separately, so they
                # stay part of this file's error.
                raise
            unknown_fields.extend(formatted)
            cleaned = copy.deepcopy(config)
            remove_paths(cleaned, unknown_paths)
            schema.load(cleaned)
            if real_errors is not None:
                raise ValidationError(real_errors) from ex
            configs[file_name] = config
            return

        remove_paths(config, unknown_paths)
        if warnings is not None:
            warnings.extend(formatted)
        if real_errors is not None:
            raise ValidationError(real_errors) from ex
        schema.load(config)

    configs[file_name] = config


def remove_root(file_path: str) -> str:
    """Remove the first directory of a path"""
    full_path = PurePosixPath(file_path)
    relative_path = PurePosixPath(*full_path.parts[1:])
    return str(relative_path)


class MetadataSchema(Schema):
    version = fields.String(required=True, validate=validate.Equal(IMPORT_VERSION))
    type = fields.String(required=False)
    timestamp = fields.DateTime()


class ImportFormatValidationError(ValidationError):
    """The bundle has malformed serialized content."""


def load_yaml(file_name: str, content: str) -> dict[str, Any]:
    """Try to load a YAML file"""
    try:
        return yaml.safe_load(content)
    except yaml.YAMLError as ex:
        # This is already correctly rejected as an invalid import below (and
        # surfaced to the client as a 400/422, not a 500) — ``yaml.safe_load``
        # refuses unsafe tags (e.g. ``!!python/object/apply:...``) on its own.
        # Log at warning (no full traceback) so malformed/malicious uploads
        # don't page anyone as an unhandled error.
        logger.warning("Invalid YAML in %s: %s", file_name, ex)
        raise ImportFormatValidationError({file_name: "Not a valid YAML file"}) from ex


def load_metadata(contents: dict[str, str]) -> dict[str, str]:
    """Apply validation and load a metadata file"""
    if METADATA_FILE_NAME not in contents:
        # if the contents have no METADATA_FILE_NAME this is probably
        # a original export without versioning that should not be
        # handled by this command
        raise IncorrectVersionError(f"Missing {METADATA_FILE_NAME}")

    metadata = load_yaml(METADATA_FILE_NAME, contents[METADATA_FILE_NAME])
    try:
        MetadataSchema().load(metadata)
    except ValidationError as ex:
        # if the version doesn't match raise an exception so that the
        # dispatcher can try a different command version
        if "version" in ex.messages:
            raise IncorrectVersionError(ex.messages["version"][0]) from ex

        # otherwise we raise the validation error
        ex.messages = {METADATA_FILE_NAME: ex.messages}
        raise

    return metadata


def validate_metadata_type(
    metadata: Optional[dict[str, str]],
    type_: str,
    exceptions: list[ValidationError],
) -> None:
    """Validate that the type declared in METADATA_FILE_NAME is correct"""
    if metadata and "type" in metadata:
        type_validator = validate.Equal(type_)
        try:
            type_validator(metadata["type"])
        except ValidationError as exc:
            exc.messages = {METADATA_FILE_NAME: {"type": exc.messages}}
            exceptions.append(exc)


def database_connection_identity_unchanged(
    stored_uri: Optional[str], incoming_uri: Optional[str]
) -> bool:
    """
    Whether an incoming database config still points at the same connection
    (driver, host, port -- everything except the credential) as the stored one.

    Stored secrets may only be re-attached to an import when this holds:
    database UUIDs are not secrets (they appear in every exported bundle and
    in API responses), so re-attaching secrets on a UUID match alone would
    let a hostile bundle repoint an existing connection at an
    attacker-controlled server that then receives the victim's real
    credentials.
    """
    if not stored_uri or not incoming_uri:
        return False
    try:
        stored = make_url_safe(stored_uri)._replace(password=None)
        incoming = make_url_safe(incoming_uri)._replace(password=None)
    except Exception:  # pylint: disable=broad-except
        # An unparseable URI cannot be compared; never attach secrets to it.
        return False
    # Compare the full URL minus the credential, not just host/port: query
    # arguments become driver connect args and can themselves redirect the
    # connection (e.g. ``?host=`` for postgres drivers).
    return stored == incoming


# pylint: disable=too-many-locals,too-many-arguments
# ruff: noqa: C901
def load_configs(
    contents: dict[str, str],
    schemas: dict[str, Schema],
    passwords: dict[str, str],
    exceptions: list[ValidationError],
    ssh_tunnel_passwords: dict[str, str],
    ssh_tunnel_private_keys: dict[str, str],
    ssh_tunnel_priv_key_passwords: dict[str, str],
    encrypted_extra_secrets: dict[str, dict[str, str]],
    *,
    ignore_unknown_fields: bool = False,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """
    Parse and validate every config file in ``contents``.

    Per-file validation failures are appended to ``exceptions`` rather than
    raised. When ``ignore_unknown_fields`` is set, keys the schemas do not
    declare are removed from the returned configs and described in
    ``warnings`` instead of failing the file. Otherwise they are collected
    across all files into one ``ValidationError`` keyed by
    ``UNKNOWN_FIELDS_KEY``, kept apart from each file's own errors so that
    neither hides the other (see ``_load_config_with_schema``).
    """
    configs: dict[str, Any] = {}
    unknown_fields: list[str] = []

    # load existing databases so we can apply the password validation
    db_passwords: dict[str, str] = {
        str(uuid): password
        for uuid, password in db.session.query(Database.uuid, Database.password).all()
    }
    # load existing ssh_tunnels so we can apply the password validation
    db_ssh_tunnel_passwords: dict[str, str] = {
        str(uuid): password
        for uuid, password in db.session.query(SSHTunnel.uuid, SSHTunnel.password).all()
    }
    # load existing ssh_tunnels so we can apply the private_key validation
    db_ssh_tunnel_private_keys: dict[str, str] = {
        str(uuid): private_key
        for uuid, private_key in db.session.query(
            SSHTunnel.uuid, SSHTunnel.private_key
        ).all()
    }
    # load existing ssh_tunnels so we can apply the private_key_password validation
    db_ssh_tunnel_priv_key_passws: dict[str, str] = {
        str(uuid): private_key_password
        for uuid, private_key_password in db.session.query(
            SSHTunnel.uuid, SSHTunnel.private_key_password
        ).all()
    }
    # load connection endpoints so stored secrets are only re-attached to a
    # config that still points at the same endpoint (see
    # database_connection_identity_unchanged)
    db_sqlalchemy_uris: dict[str, str] = {
        str(uuid): sqlalchemy_uri
        for uuid, sqlalchemy_uri in db.session.query(
            Database.uuid, Database.sqlalchemy_uri
        ).all()
    }
    db_ssh_tunnel_servers: dict[str, tuple[Any, Any]] = {
        str(uuid): (server_address, server_port)
        for uuid, server_address, server_port in db.session.query(
            SSHTunnel.uuid, SSHTunnel.server_address, SSHTunnel.server_port
        ).all()
    }
    for file_name, content in contents.items():
        # skip directories
        if not content:
            continue

        # Bound up front so the ``except ValidationError`` diagnostic below
        # stays valid even when ``load_yaml`` raises before the assignment
        # completes (unparseable YAML).
        config: dict[str, Any] | None = None
        prefix = file_name.split("/")[0]
        schema = schemas.get(f"{prefix}/")
        if schema:
            try:
                config = load_yaml(file_name, content)
                if not isinstance(config, dict):
                    # A syntactically valid YAML document whose top-level
                    # value is a scalar or list (not a mapping) has no
                    # fields to validate against the schema; report it the
                    # same way as unparseable YAML instead of letting the
                    # ``.get()`` calls below raise an unhandled AttributeError.
                    raise ImportFormatValidationError(
                        {file_name: "Not a valid YAML file"}
                    )

                # Stored secrets are only reusable when the incoming config
                # still points at the same endpoint as the stored one; a UUID
                # match alone must never rebind stored credentials to a new
                # host (see database_connection_identity_unchanged).
                db_secrets_reusable = (
                    prefix == "databases"
                    and database_connection_identity_unchanged(
                        db_sqlalchemy_uris.get(str(config.get("uuid"))),
                        config.get("sqlalchemy_uri"),
                    )
                )
                incoming_tunnel = config.get("ssh_tunnel") or {}
                stored_tunnel_server = db_ssh_tunnel_servers.get(
                    str(config.get("uuid"))
                )
                tunnel_secrets_reusable = (
                    prefix == "databases"
                    and stored_tunnel_server is not None
                    and (
                        incoming_tunnel.get("server_address"),
                        incoming_tunnel.get("server_port"),
                    )
                    == stored_tunnel_server
                )

                # populate passwords from the request, from YAML config,
                # or from existing DBs
                if file_name in passwords:
                    config["password"] = passwords[file_name]
                elif prefix == "databases" and config.get("password"):
                    # password already in YAML config, keep it
                    pass
                elif db_secrets_reusable and config["uuid"] in db_passwords:
                    config["password"] = db_passwords[config["uuid"]]

                # populate ssh_tunnel_passwords from the request or from existing DBs
                if file_name in ssh_tunnel_passwords:
                    config["ssh_tunnel"]["password"] = ssh_tunnel_passwords[file_name]
                elif (
                    tunnel_secrets_reusable
                    and config["uuid"] in db_ssh_tunnel_passwords
                ):
                    config["ssh_tunnel"]["password"] = db_ssh_tunnel_passwords[
                        config["uuid"]
                    ]

                # populate ssh_tunnel_private_keys from the request or from existing DBs
                if file_name in ssh_tunnel_private_keys:
                    config["ssh_tunnel"]["private_key"] = ssh_tunnel_private_keys[
                        file_name
                    ]
                elif (
                    tunnel_secrets_reusable
                    and config["uuid"] in db_ssh_tunnel_private_keys
                ):
                    config["ssh_tunnel"]["private_key"] = db_ssh_tunnel_private_keys[
                        config["uuid"]
                    ]

                # populate ssh_tunnel_passwords from the request or from existing DBs
                if file_name in ssh_tunnel_priv_key_passwords:
                    config["ssh_tunnel"]["private_key_password"] = (
                        ssh_tunnel_priv_key_passwords[file_name]
                    )
                elif (
                    tunnel_secrets_reusable
                    and config["uuid"] in db_ssh_tunnel_priv_key_passws
                ):
                    config["ssh_tunnel"]["private_key_password"] = (
                        db_ssh_tunnel_priv_key_passws[config["uuid"]]
                    )

                # populate encrypted_extra secrets from the request
                # The secrets dict maps JSONPath -> value
                # e.g., {"$.oauth2_client_info.secret": "actual_value"}
                if file_name in encrypted_extra_secrets and config.get(
                    "masked_encrypted_extra"
                ):
                    file_secrets = encrypted_extra_secrets[file_name]
                    if not isinstance(file_secrets, dict):
                        raise ValidationError(
                            {
                                "encrypted_extra_secrets": [
                                    "Must map JSONPath expressions to their values."
                                ]
                            }
                        )
                    # Normalize escape sequences (needed for PEM keys/certs)
                    normalized_secrets = {
                        path: value.replace("\\n", "\n")
                        if isinstance(value, str)
                        else value
                        for path, value in file_secrets.items()
                    }
                    temp_dict = json.loads(config["masked_encrypted_extra"])
                    temp_dict = json.set_masked_fields(temp_dict, normalized_secrets)
                    config["masked_encrypted_extra"] = json.dumps(temp_dict)

                # Normalize example data URLs before schema validation
                if prefix == "datasets" and "data" in config:
                    from superset.examples.helpers import normalize_example_data_url

                    config["data"] = normalize_example_data_url(config["data"])

                _load_config_with_schema(
                    schema,
                    file_name,
                    config,
                    configs,
                    ignore_unknown_fields=ignore_unknown_fields,
                    warnings=warnings,
                    unknown_fields=unknown_fields,
                )
            except ValidationError as exc:
                logger.warning(
                    "Schema validation failed for %s (prefix: %s): %s",
                    file_name,
                    prefix,
                    exc.messages,
                )
                # Log field names only; full values can be huge (e.g. inline
                # example data) and drown out the validation error above. Guard
                # the diagnostic so it can never raise and mask the validation
                # error: config may be a non-mapping or have unsortable keys.
                if isinstance(config, dict):
                    field_names = ", ".join(sorted(map(str, config)))
                    logger.debug(
                        "Config fields present in %s: %s", file_name, field_names
                    )
                else:
                    logger.debug(
                        "Config in %s is not a mapping (type: %s)",
                        file_name,
                        type(config).__name__,
                    )
                if file_name not in exc.messages:
                    exc.messages = {file_name: exc.messages}
                exceptions.append(exc)
            except json.JSONDecodeError as exc:
                # masked_encrypted_extra comes straight from the imported YAML
                # (before schema validation) and may not be valid JSON. Convert
                # the raw decode error into a ValidationError so it flows into
                # the aggregated CommandInvalidError like every other per-file
                # validation failure, instead of escaping as an opaque 500.
                logger.warning(
                    "Invalid JSON in masked_encrypted_extra for %s: %s",
                    file_name,
                    exc,
                )
                exceptions.append(
                    ValidationError({file_name: {"masked_encrypted_extra": [str(exc)]}})
                )
            except KeyError as exc:
                # Some config fields (e.g. `uuid`, `ssh_tunnel`) are read
                # directly from the imported YAML before schema validation runs;
                # a config missing one of these keys raises a raw KeyError
                # instead of failing validation cleanly like every other
                # per-file error. Convert it into a ValidationError so it flows
                # into the same aggregated error path.
                field = str(exc).strip("'\"")
                logger.warning(
                    "Missing required key %s in config for %s (prefix: %s)",
                    exc,
                    file_name,
                    prefix,
                )
                exceptions.append(
                    ValidationError(
                        {file_name: {field: ["Missing data for required field."]}}
                    )
                )

    if unknown_fields:
        exceptions.append(ValidationError({UNKNOWN_FIELDS_KEY: unknown_fields}))

    return configs


def is_valid_config(file_name: str) -> bool:
    path = Path(file_name)

    # ignore system files that might've been added to the bundle
    if path.name.startswith(".") or path.name.startswith("_"):
        return False

    # ensure extension is YAML
    if path.suffix.lower() not in {".yaml", ".yml"}:
        return False

    return True


@contextmanager
def open_import_bundle(upload: Union[IO[bytes], FileStorage]) -> Iterator[ZipFile]:
    """
    Open an uploaded import bundle as a ZIP file.

    ``zipfile.is_zipfile`` only validates the end-of-central-directory record,
    so a corrupt or truncated archive can pass it and still fail when opened
    or when a member is read. Depending on the damage, ``zipfile`` raises:

    - ``BadZipFile`` for a corrupt central directory, header, or CRC;
    - ``zlib.error`` for a corrupt deflate stream;
    - ``NotImplementedError`` for an unsupported compression method;
    - ``RuntimeError`` for an encrypted member (password required);
    - ``EOFError`` for a truncated member;
    - ``OSError`` for a corrupt bzip2 stream;
    - ``lzma.LZMAError`` for a corrupt LZMA stream.

    Convert those errors into ``IncorrectFormatError`` so the API returns a 422
    instead of a 500. Because some of these exception types are broad, the
    body of the ``with`` block should be limited to reading the bundle.
    """
    try:
        with ZipFile(upload) as bundle:
            yield bundle
    except (
        BadZipFile,
        zlib.error,
        NotImplementedError,
        RuntimeError,
        EOFError,
        OSError,
        lzma.LZMAError,
    ) as ex:
        raise IncorrectFormatError("Invalid or corrupted ZIP file") from ex


def get_contents_from_bundle(bundle: ZipFile) -> dict[str, str]:
    # An unsafe bundle (oversized member, oversized total, or high compress
    # ratio) is user-fixable bad input, so surface it as a 422, not a 500.
    try:
        check_is_safe_zip(bundle)
    except SupersetException as ex:
        raise IncorrectFormatError(ex.message) from ex
    contents: dict[str, str] = {}
    for file_name in bundle.namelist():
        if not is_valid_config(file_name):
            continue
        try:
            contents[remove_root(file_name)] = bundle.read(file_name).decode()
        except UnicodeDecodeError as ex:
            raise IncorrectFormatError(
                f"File {remove_root(file_name)} is not valid UTF-8"
            ) from ex
    return contents


# pylint: disable=consider-using-transaction
# ruff: noqa: C901
@transaction()
def import_tag(
    target_tag_names: list[str],
    contents: dict[str, Any],
    object_id: int,
    object_type: str,
    db_session: Session,
) -> list[int]:
    """Handles the import logic for tags for charts and dashboards"""

    if not feature_flag_manager.is_feature_enabled("TAGGING_SYSTEM"):
        return []

    tag_descriptions = {}
    new_tag_ids = []

    if "tags.yaml" in contents:
        try:
            tags_config = yaml.safe_load(contents["tags.yaml"])
        except yaml.YAMLError as err:
            # ``yaml.safe_load`` already refused anything unsafe here; this
            # is an expected validation outcome for a malformed/malicious
            # bundle, not a server fault, so log at warning (no traceback)
            # instead of error to avoid paging noise.
            logger.warning("Error parsing tags.yaml: %s", err)
            tags_config = {}

        for tag_info in tags_config.get("tags", []):
            tag_name = tag_info.get("tag_name")
            description = tag_info.get("description", None)
            if tag_name:
                tag_descriptions[tag_name] = description

    existing_assocs = (
        db_session.query(TaggedObject)
        .filter_by(object_id=object_id, object_type=object_type)
        .all()
    )

    existing_tags = {
        tag.name: tag
        for tag in db_session.query(Tag).filter(Tag.name.in_(target_tag_names))
    }

    for tag_name in target_tag_names:
        try:
            # Isolate each tag operation in a SAVEPOINT so a failure (e.g. a
            # concurrent unique-constraint violation) rolls back only the failed
            # tag and leaves the session usable for the remaining tags, instead
            # of poisoning the session with a pending-rollback state.
            with db_session.begin_nested():
                tag = existing_tags.get(tag_name)

                # If tag does not exist, create it
                if tag is None:
                    description = tag_descriptions.get(tag_name, None)
                    tag = Tag(name=tag_name, description=description, type="custom")
                    db_session.add(tag)
                    existing_tags[tag_name] = tag  # Update the existing_tags dictionary

                # Ensure the association with the object
                tagged_object = (
                    db_session.query(TaggedObject)
                    .filter_by(
                        object_id=object_id, object_type=object_type, tag_id=tag.id
                    )
                    .first()
                )
                if not tagged_object:
                    new_tagged_object = TaggedObject(
                        tag_id=tag.id, object_id=object_id, object_type=object_type
                    )
                    db_session.add(new_tagged_object)

            # Only record the tag as imported once the SAVEPOINT has been
            # released (and its pending inserts flushed) without error; the
            # nested block's own flush can still fail on a concurrent
            # unique-constraint violation, in which case this line must not
            # run.
            new_tag_ids.append(tag.id)

        except SQLAlchemyError as err:
            logger.error(
                "Error processing tag '%s' for %s ID %d: %s",
                tag_name,
                object_type,
                object_id,
                err,
            )
            # The SAVEPOINT was rolled back by begin_nested(); the session is
            # still usable for the remaining tags.
            continue

    # Remove old tags not in the new config
    for tag in existing_assocs:
        if tag.tag_id not in new_tag_ids:
            db_session.delete(tag)

    return new_tag_ids


def safe_insert_dashboard_chart_relationships(
    dashboard_chart_ids: list[tuple[int, int]],
) -> None:
    """
    Safely insert dashboard-chart relationships, handling duplicates.

    This function checks for existing relationships and only inserts new ones
    to avoid duplicate key constraint errors.
    """
    from sqlalchemy.sql import select

    if not dashboard_chart_ids:
        return

    # Get existing relationships only for dashboards being updated
    dashboard_ids = {dashboard_id for dashboard_id, _ in dashboard_chart_ids}
    existing_relationships = db.session.execute(
        select(dashboard_slices.c.dashboard_id, dashboard_slices.c.slice_id).where(
            dashboard_slices.c.dashboard_id.in_(dashboard_ids)
        )
    ).fetchall()
    existing_relationships_set = {(row[0], row[1]) for row in existing_relationships}

    # Filter out relationships that already exist
    new_relationships = [
        (dashboard_id, chart_id)
        for dashboard_id, chart_id in dashboard_chart_ids
        if (dashboard_id, chart_id) not in existing_relationships_set
    ]

    # Insert new relationships in bulk, deduplicating to avoid unique constraint issues

    if unique_new_relationships := set(new_relationships):
        _prime_versioning_unit_of_work()
        db.session.execute(
            dashboard_slices.insert(),
            [
                {"dashboard_id": dashboard_id, "slice_id": chart_id}
                for dashboard_id, chart_id in unique_new_relationships
            ],
        )


def _prime_versioning_unit_of_work() -> None:
    """Ensure Continuum has a unit-of-work for the current connection.

    ``dashboard_slices`` is a Continuum-tracked (versioned) association
    table, so a raw Core INSERT/DELETE on it fires Continuum's engine-level
    ``before_execute`` listener, which looks up a unit-of-work for the
    connection and raises ``KeyError`` when none is registered (the same
    failure class the dashboard test factory hit). The normal import flow
    registers one via prior ORM flushes, so this is belt-and-suspenders for
    a bulk relationship insert that might run before any flush on the
    connection. No-op (the listener is detached) when version capture is
    disabled, which is the shipped default; never allowed to break an import.
    """
    try:
        # pylint: disable=import-outside-toplevel
        from sqlalchemy_continuum import versioning_manager

        # Mirror the exact condition Continuum's track_association_operations
        # listener uses to decide whether it acts (versioning OR
        # native_versioning), so the prime can't skip while the listener runs.
        options = versioning_manager.options
        if options.get("versioning") or options.get("native_versioning"):
            versioning_manager.unit_of_work(db.session)
    except Exception:  # pylint: disable=broad-except
        logger.warning(
            "versioning: could not prime Continuum unit-of-work before a "
            "bulk dashboard_slices insert; proceeding without it.",
            exc_info=True,
        )


def get_resource_mappings_batched(
    model_class: Type[Any],
    batch_size: int = 1000,
    value_func: Callable[[Any], Any] = lambda x: x.id,
) -> Dict[str, Any]:
    offset = 0
    mapping = {}
    while True:
        batch = db.session.query(model_class).limit(batch_size).offset(offset).all()
        if not batch:
            break
        mapping.update({str(x.uuid): value_func(x) for x in batch})
        offset += batch_size
    return mapping


def find_existing_for_import(model_cls: type[Any], uuid: str) -> Any | None:
    """Look up an existing row by UUID for an import, including soft-deleted matches.

    Bypasses the soft-delete visibility filter so a soft-deleted row with
    the matching UUID is returned, not hidden. Side-effect-free: returns
    the row as-is whether it's live or soft-deleted (or ``None`` if no
    row exists). The caller is responsible for deciding what to do with
    a soft-deleted match.

    **Canonical pattern — restore in place.** The dashboard importer
    (``superset/commands/dashboard/importers/v1/utils.py``) establishes
    the reference handling: after validating permissions/editorship, clear
    ``deleted_at`` on the existing row (``existing.restore()``) and apply
    the config as an update, preserving the PK and all relationship rows
    (junction tables, editor/viewer subjects, tags) that a hard delete would
    cascade away. Entity importers adopting soft delete should follow the
    same pattern so re-import semantics stay uniform across entities.
    :func:`clear_soft_deleted_for_import` (hard-delete-and-replace) is the
    escape hatch for entities where restore-in-place is unworkable —
    prefer restore-in-place unless there's a specific reason not to.

    Splitting the lookup from any destructive cleanup keeps the
    destructive action explicit at the call site, so a future change
    that adds a permission check on the overwrite path doesn't
    silently leave a "duck around it via soft-delete" backdoor.
    """
    return (
        db.session.query(model_cls)
        .execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {model_cls}})
        .filter_by(uuid=uuid)
        .first()
    )


def find_existing_by_import_identity(
    model_cls: type[Any], config: dict[str, Any]
) -> Any | None:
    """Look up an active row by the identity an import would bind it to.

    ``ImportExportMixin.import_from_dict`` does not match on ``uuid`` alone: it
    matches on a disjunction of *every* unique constraint the model declares,
    dropping the keys the incoming config leaves null. A config carrying a
    fresh ``uuid`` can therefore still be matched-and-updated onto an existing
    row through one of those other constraints.

    A caller that gates an overwrite on a ``uuid`` hit alone (see
    :func:`find_existing_for_import`) would miss that row and let the import
    update it ungated, so this resolves the same identity the import will,
    using the model's own constraint metadata rather than a copy of it that can
    drift. Returns ``None`` for models whose only unique key is ``uuid``.

    Soft-deleted rows are excluded: they are invisible to
    ``import_from_dict`` too, so they cannot be reached this way. Callers that
    need them use :meth:`DatasetDAO.find_soft_deleted_logical_duplicate` and
    friends, which apply the *semantic* identity rules (default-catalog
    normalization) rather than mirroring the import lookup.

    Results are ordered by primary key: not every logical unique constraint is
    enforced physically (see ``SqlaTable.__table_args__``), so duplicates can
    exist and the gate must pick the same row every time.
    """
    # pylint: disable=protected-access
    predicates = []
    for columns in model_cls._unique_constraints():
        if "uuid" in columns:
            continue
        # Mirror ``import_from_dict``: a key the config leaves null drops out of
        # the predicate instead of being matched as ``IS NULL``.
        terms = [
            getattr(model_cls, column) == config[column]
            for column in sorted(columns)
            if config.get(column) is not None
        ]
        if terms:
            predicates.append(and_(*terms))

    if not predicates:
        return None

    return (
        db.session.query(model_cls)
        .filter(or_(*predicates))
        .order_by(model_cls.id)
        .first()
    )


def clear_soft_deleted_for_import(existing: Any) -> None:
    """Hard-delete a soft-deleted row to free its UUID for re-import.

    Uses ``db.session.delete()`` rather than a raw Core ``DELETE`` so
    the ORM ``after_delete`` event listeners fire. Cleanup that depends
    on those listeners would otherwise be skipped — notably tag rows in
    ``tagged_object`` (cleaned up by ``ObjectUpdater.after_delete`` in
    ``superset/tags/core.py``; the table's ``object_id`` is a plain
    integer, not a foreign key, so the database cannot cascade them)
    and dataset permission-view rows (cleaned up by
    ``SqlaTable.after_delete`` in ``superset/connectors/sqla/models.py``).

    Caller contract: ``existing`` must be a soft-deleted row returned
    from :func:`find_existing_for_import`. Callers should run their
    overwrite / permission validation *before* invoking this so the
    destructive action only happens once the import path is committed
    to proceeding.
    """
    db.session.delete(existing)
    db.session.flush()


def apply_extra_import_fields(
    model: Any, asset_type: str, extra: dict[str, Any] | None
) -> None:
    """Hand the exported ``extra`` mapping to the deployment's import handler.

    No-op unless ``EXTRA_ASSET_IMPORT_HANDLER`` is configured, so imports are
    unchanged by default. Called once the asset exists and has an id.
    """
    if not extra:
        return
    if handler := current_app.config.get("EXTRA_ASSET_IMPORT_HANDLER"):
        handler(model, asset_type, extra)

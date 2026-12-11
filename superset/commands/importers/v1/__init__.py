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

import copy
import logging
from typing import Any, cast, TYPE_CHECKING

from flask_babel import gettext as _
from marshmallow import Schema, validate  # noqa: F401
from marshmallow.exceptions import ValidationError
from sqlalchemy.orm import Session  # noqa: F401

from superset import db
from superset.commands.base import BaseCommand
from superset.commands.exceptions import CommandException, CommandInvalidError
from superset.commands.importers.v1.utils import (
    _is_missing_password_rejection,
    ImportFormatValidationError,
    load_configs,
    load_metadata,
    load_yaml,  # noqa: F401
    METADATA_FILE_NAME,  # noqa: F401
    validate_metadata_type,
)
from superset.daos.base import BaseDAO
from superset.models.core import Database  # noqa: F401
from superset.utils.decorators import transaction

if TYPE_CHECKING:
    from superset.datasets.schemas import ImportV1DatasetSchema

logger = logging.getLogger(__name__)


def _is_overwrite_rejection(errors: Any) -> bool:
    """
    Whether a validation error is the expected "already exists, pass
    `overwrite=true`" rejection raised by ``_prevent_overwrite_existing_model``,
    as opposed to a format/schema validation failure.
    """
    messages = errors if isinstance(errors, list) else [errors]
    return any("overwrite=true" in str(message) for message in messages)


def import_validation_error(
    model_name: str, exceptions: list[ValidationError]
) -> CommandInvalidError:
    """Build the import message and preserve the structured validation errors."""
    detailed_errors = []
    for ex in exceptions:
        if hasattr(ex, "messages") and isinstance(ex.messages, dict):
            for file_name, errors in ex.messages.items():
                # The "already exists, pass overwrite=true" check and
                # the "must provide a password for a masked field"
                # check are both expected, user-recoverable outcomes
                # (re-importing without the flag, or without
                # supplying a replacement for a masked secret), not
                # server-side problems, so they're logged at DEBUG;
                # other validation failures (format/schema issues)
                # stay at WARNING since they can be bugs.
                log = (
                    logger.debug
                    if (
                        _is_overwrite_rejection(errors)
                        or _is_missing_password_rejection(errors)
                    )
                    else logger.warning
                )
                log("Validation failed for %s: %s", file_name, errors)
                detailed_errors.append(f"{file_name}: {errors}")
        else:
            logger.warning("Import validation error: %s", ex)
            detailed_errors.append(str(ex))

    error_summary = "; ".join(detailed_errors)
    message = f"Error importing {model_name}: {error_summary}"
    if any(isinstance(ex, ImportFormatValidationError) for ex in exceptions):
        message += ". " + _(
            "Re-export the assets from a compatible Superset version, "
            "then retry with the new file."
        )
    return CommandInvalidError(message, exceptions)


class ImportModelsCommand(BaseCommand):
    """Import models"""

    dao = BaseDAO
    model_name = "model"
    prefix = ""
    schemas: dict[str, Schema] = {}
    import_error = CommandException

    # pylint: disable=unused-argument
    def __init__(self, contents: dict[str, str], *args: Any, **kwargs: Any):
        self.contents = contents
        self.passwords: dict[str, str] = kwargs.get("passwords") or {}
        self.ssh_tunnel_passwords: dict[str, str] = (
            kwargs.get("ssh_tunnel_passwords") or {}
        )
        self.ssh_tunnel_private_keys: dict[str, str] = (
            kwargs.get("ssh_tunnel_private_keys") or {}
        )
        self.ssh_tunnel_priv_key_passwords: dict[str, str] = (
            kwargs.get("ssh_tunnel_priv_key_passwords") or {}
        )
        self.encrypted_extra_secrets: dict[str, dict[str, str]] = (
            kwargs.get("encrypted_extra_secrets") or {}
        )
        self.overwrite: bool = kwargs.get("overwrite", False)
        self._configs: dict[str, Any] = {}
        self.ignore_unknown_fields: bool = kwargs.get("ignore_unknown_fields", False)
        self.warnings: list[str] = []
        self.schemas = dict(self.schemas)
        if dataset_schema := self.schemas.get("datasets/"):
            dataset_schema = cast(
                "ImportV1DatasetSchema", copy.deepcopy(dataset_schema)
            )
            dataset_schema.overwrite_existing = self._dataset_overwrite()
            self.schemas["datasets/"] = dataset_schema

    def _dataset_overwrite(self) -> bool:
        """Whether this command writes existing bundled datasets."""
        return False

    @staticmethod
    # ruff: noqa: C901
    def _import(
        configs: dict[str, Any],
        overwrite: bool = False,
        contents: dict[str, Any] | None = None,
    ) -> None:
        raise NotImplementedError("Subclasses MUST implement _import")

    @classmethod
    def _get_uuids(cls) -> set[str]:
        return {str(model.uuid) for model in db.session.query(cls.dao.model_cls).all()}

    @transaction()
    def run(self) -> None:
        self.validate()

        # Declare the high-level avenue before any session writes. The
        # change-record listener reads this on its first after_flush
        # for the resulting ``version_transaction`` row and stamps
        # ``version_transaction.action_kind = 'import'``. Lets operators
        # explain otherwise-confusing diffs ("Cleared default_filters")
        # as "this was an import".
        # Method-scoped import — defers the versioning bootstrap path
        # out of this command's module-load graph; see ``changes.py``
        # module docstring for the broader init-order rationale.
        from superset.versioning.changes import ACTION_KIND_IMPORT, ACTION_KIND_KEY

        db.session.info[ACTION_KIND_KEY] = ACTION_KIND_IMPORT

        try:
            self._import(self._configs, self.overwrite, self.contents)
        except CommandException:
            raise
        except Exception as ex:
            raise self.import_error() from ex

    def validate(self) -> None:  # noqa: F811
        exceptions: list[ValidationError] = []
        self.warnings.clear()

        # verify that the metadata file is present and valid
        try:
            metadata: dict[str, str] | None = load_metadata(self.contents)
        except ValidationError as exc:
            exceptions.append(exc)
            metadata = None
        if self.dao.model_cls:
            validate_metadata_type(metadata, self.dao.model_cls.__name__, exceptions)

        # load the configs and make sure we have confirmation to overwrite existing models  # noqa: E501
        self._configs = load_configs(
            self.contents,
            self.schemas,
            self.passwords,
            exceptions,
            self.ssh_tunnel_passwords,
            self.ssh_tunnel_private_keys,
            self.ssh_tunnel_priv_key_passwords,
            self.encrypted_extra_secrets,
            ignore_unknown_fields=self.ignore_unknown_fields,
            warnings=self.warnings,
        )
        self._prevent_overwrite_existing_model(exceptions)

        if exceptions:
            raise import_validation_error(self.model_name, exceptions)

    def _reused_dependency_uuids(self) -> set[str]:
        """
        UUIDs of bundled ``prefix`` files that are only dependencies of other
        files. Existing ones are reused unchanged, so they skip the overwrite
        check.
        """
        return set()

    def _prevent_overwrite_existing_model(  # pylint: disable=invalid-name
        self, exceptions: list[ValidationError]
    ) -> None:
        """check if the object exists and shouldn't be overwritten"""
        if not self.overwrite:
            existing_uuids = self._get_uuids() - self._reused_dependency_uuids()
            for file_name, config in self._configs.items():
                if (
                    file_name.startswith(self.prefix)
                    and config["uuid"] in existing_uuids
                ):
                    exceptions.append(
                        ValidationError(
                            {
                                file_name: (
                                    f"{self.model_name.title()} already exists "
                                    "and `overwrite=true` was not passed"
                                ),
                            }
                        )
                    )

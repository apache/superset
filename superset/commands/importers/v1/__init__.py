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
from typing import Any, cast, TYPE_CHECKING

from marshmallow import Schema, validate  # noqa: F401
from marshmallow.exceptions import ValidationError
from sqlalchemy.orm import Session  # noqa: F401

from superset import db
from superset.commands.base import BaseCommand
from superset.commands.exceptions import CommandException, CommandInvalidError
from superset.commands.importers.v1.data_loads import deferred_data_loads
from superset.commands.importers.v1.errors import import_error_context
from superset.commands.importers.v1.utils import (
    load_configs,
    load_metadata,
    load_yaml,  # noqa: F401
    METADATA_FILE_NAME,  # noqa: F401
    summarize_validation_errors,
    validate_metadata_type,
)
from superset.daos.base import BaseDAO
from superset.models.core import Database  # noqa: F401
from superset.utils.decorators import transaction

if TYPE_CHECKING:
    from superset.datasets.schemas import ImportV1DatasetSchema


def import_validation_error(
    model_name: str, exceptions: list[ValidationError]
) -> CommandInvalidError:
    """Build the import message and preserve the structured validation errors."""
    return CommandInvalidError(
        summarize_validation_errors(model_name, exceptions), exceptions
    )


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

    def _bundle_label(self) -> str:
        """The name a failure outside the per-file imports is reported under."""
        return f"{self.model_name.replace('_', ' ')} bundle"

    def _import_kwargs(self) -> dict[str, Any]:
        """Extra keyword arguments for ``_import``, from command state.

        ``_import`` is a static method in every subclass, so a command
        whose import needs instance state (its warnings list, say)
        passes it through here instead of overriding ``_import`` as an
        instance method.
        """
        return {}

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
        configs, warnings = self._configs_from_validate()
        # Callers read ``command.warnings`` after ``run()``.
        self.warnings = warnings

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

        # Data loads deferred by the per-file imports run when the
        # ``deferred_data_loads`` block exits, after the per-file error
        # contexts have closed. Each load is reported by the context of the
        # file that deferred it; the bundle-level context reports a load
        # deferred outside any of them against the bundle. A failure of the
        # import step itself is a ``CommandException`` by the time it reaches
        # that context, which re-raises it (a bare ``ForbiddenError`` is
        # reported as a refusal).
        with import_error_context(self._bundle_label()), deferred_data_loads():
            try:
                self._import(
                    configs,
                    self.overwrite,
                    self.contents,
                    **self._import_kwargs(),
                )
            except CommandException:
                raise
            except Exception as ex:
                raise self.import_error() from ex

    def validate(  # type: ignore[override]  # noqa: F811
        self,
    ) -> tuple[dict[str, Any], list[str]]:
        return self._validated_configs()

    def _configs_from_validate(self) -> tuple[dict[str, Any], list[str]]:
        """Run ``validate()`` and return the configs and warnings it checked.

        ``validate()`` stays the extension point, so a subclass that only
        overrides it still has those checks run. The built-in ``validate()``
        returns the checked pair, and ``run()`` uses that pair.
        """
        validated = self.validate()
        if validated is None:
            return self._validated_configs()
        return validated

    def _validated_configs(self) -> tuple[dict[str, Any], list[str]]:
        """Parse and check the bundle without storing configs or warnings."""
        exceptions: list[ValidationError] = []
        warnings: list[str] = []

        # verify that the metadata file is present and valid
        try:
            metadata: dict[str, str] | None = load_metadata(self.contents)
        except ValidationError as exc:
            exceptions.append(exc)
            metadata = None
        if self.dao.model_cls:
            validate_metadata_type(metadata, self.dao.model_cls.__name__, exceptions)

        # load the configs and make sure we have confirmation to overwrite existing models  # noqa: E501
        configs = load_configs(
            self.contents,
            self.schemas,
            self.passwords,
            exceptions,
            self.ssh_tunnel_passwords,
            self.ssh_tunnel_private_keys,
            self.ssh_tunnel_priv_key_passwords,
            self.encrypted_extra_secrets,
            ignore_unknown_fields=self.ignore_unknown_fields,
            warnings=warnings,
        )
        self._prevent_overwrite_existing_model(exceptions, configs)

        if exceptions:
            raise import_validation_error(self.model_name, exceptions)
        return configs, warnings

    def _reused_dependency_uuids(self, configs: dict[str, Any]) -> set[str]:
        """
        UUIDs of bundled ``prefix`` files that are only dependencies of other
        files. Existing ones are reused unchanged, so they skip the overwrite
        check.
        """
        return set()

    def _prevent_overwrite_existing_model(  # pylint: disable=invalid-name
        self, exceptions: list[ValidationError], configs: dict[str, Any]
    ) -> None:
        """check if the object exists and shouldn't be overwritten"""
        if not self.overwrite:
            existing_uuids = self._get_uuids() - self._reused_dependency_uuids(configs)
            for file_name, config in configs.items():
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

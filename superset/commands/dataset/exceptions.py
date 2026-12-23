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
from flask_babel import lazy_gettext as _
from jinja2.exceptions import TemplateError
from marshmallow.validate import ValidationError

from superset.commands.exceptions import (
    CommandException,
    CommandInvalidError,
    CreateFailedError,
    DeleteFailedError,
    ForbiddenError,
    ImportFailedError,
    ImportRefusedError,
    UpdateFailedError,
)
from superset.exceptions import SupersetSyntaxErrorException, SupersetTemplateException
from superset.sql.parse import Table

#: Errors from rendering a virtual dataset's Jinja SQL with its template params
#: -- the set ``get_rendered_sql`` reports as a query error at execution. A
#: define/repoint path that renders the SQL to authorize it reports these as
#: invalid input rather than letting them surface as a 500.
TEMPLATE_RENDER_ERRORS: tuple[type[Exception], ...] = (
    TemplateError,
    SupersetSyntaxErrorException,
    SupersetTemplateException,
    TypeError,
)


def get_template_render_error_msg(ex: Exception) -> str:
    """The message ``get_rendered_sql`` would report for a render error."""
    if isinstance(ex, TemplateError):
        detail = ex.message or str(ex)
    elif isinstance(ex, SupersetSyntaxErrorException):
        detail = str(ex.errors[0].message if ex.errors else ex)
    else:
        detail = str(ex)
    return str(_("Error while rendering virtual dataset query: %(msg)s", msg=detail))


def get_dataset_exist_error_msg(table: Table) -> str:
    """Render a readable display name, not the URL-encoded Table identity."""
    name = ".".join(part for part in (table.catalog, table.schema, table.table) if part)
    return str(_("Dataset %(table)s already exists", table=name))


class MultiCatalogDisabledValidationError(ValidationError):
    """
    Validation error for using a non-default catalog when multi-catalog is disabled
    """

    def __init__(self) -> None:
        super().__init__(
            [_("Only the default catalog is supported for this connection")],
            field_name="catalog",
        )


class TemplateParamsInvalidValidationError(ValidationError):
    """
    Marshmallow validation error for template params that are not a JSON object
    """

    def __init__(self) -> None:
        super().__init__(
            [_("Template parameters must be a valid JSON object.")],
            field_name="template_params",
        )


class DatasetSqlRenderValidationError(ValidationError):
    """
    Marshmallow validation error for SQL that cannot be rendered with its
    template params, and so cannot be access-checked
    """

    def __init__(self, ex: Exception) -> None:
        super().__init__([get_template_render_error_msg(ex)], field_name="sql")


class DatabaseNotFoundValidationError(ValidationError):
    """
    Marshmallow validation error for database does not exist
    """

    def __init__(self) -> None:
        super().__init__([_("Database does not exist")], field_name="database")


class DatasetExistsValidationError(ValidationError):
    """
    Marshmallow validation error for dataset already exists
    """

    def __init__(self, table: Table) -> None:
        super().__init__([get_dataset_exist_error_msg(table)], field_name="table")


class DatasetColumnNotFoundValidationError(ValidationError):
    """
    Marshmallow validation error when dataset column for update does not exist
    """

    def __init__(self) -> None:
        super().__init__([_("One or more columns do not exist")], field_name="columns")


class DatasetColumnsDuplicateValidationError(ValidationError):
    """
    Marshmallow validation error when dataset columns have a duplicate on the list
    """

    def __init__(self) -> None:
        super().__init__(
            [_("One or more columns are duplicated")], field_name="columns"
        )


class DatasetColumnDateFormatValidationError(ValidationError):
    """
    Marshmallow validation error when a column's python_date_format is one the
    dataset's database can't parse
    """

    def __init__(self, column_name: str) -> None:
        super().__init__(
            [
                _(
                    "Column %(column)s: invalid python_date_format for this "
                    "database. Use an ISO 8601 format such as %%Y-%%m-%%d or "
                    "an epoch format",
                    column=column_name,
                )
            ],
            field_name="columns",
        )


class DatasetColumnsExistsValidationError(ValidationError):
    """
    Marshmallow validation error when dataset columns already exist
    """

    def __init__(self) -> None:
        super().__init__([_("One or more columns already exist")], field_name="columns")


class DatasetMetricsNotFoundValidationError(ValidationError):
    """
    Marshmallow validation error when dataset metric for update does not exist
    """

    def __init__(self) -> None:
        super().__init__([_("One or more metrics do not exist")], field_name="metrics")


class DatasetMetricsDuplicateValidationError(ValidationError):
    """
    Marshmallow validation error when dataset metrics have a duplicate on the list
    """

    def __init__(self) -> None:
        super().__init__(
            [_("One or more metrics are duplicated")], field_name="metrics"
        )


class DatasetMetricsExistsValidationError(ValidationError):
    """
    Marshmallow validation error when dataset metrics already exist
    """

    def __init__(self) -> None:
        super().__init__([_("One or more metrics already exist")], field_name="metrics")


class TableNotFoundValidationError(ValidationError):
    """
    Marshmallow validation error when a table does not exist on the database
    """

    def __init__(self, table: Table) -> None:
        super().__init__(
            [
                _(
                    "Table [%(table)s] could not be found, "
                    "please double check your "
                    "database connection, schema, and "
                    "table name",
                    table=table,
                )
            ],
            field_name="table",
        )


class DatasetDataAccessIsNotAllowed(ValidationError):  # noqa: N818
    status = 422

    def __init__(self, message: str) -> None:
        super().__init__([_(message)], field_name="sql")


class DatasetNotFoundError(CommandException):
    status = 404
    message = _("Dataset does not exist")


class DatasetInvalidError(CommandInvalidError):
    message = _("Dataset parameters are invalid.")


class DatasetCreateFailedError(CreateFailedError):
    message = _("Dataset could not be created.")


class DatasetUpdateFailedError(UpdateFailedError):
    message = _("Dataset could not be updated.")


class DatasetRestoreFailedError(UpdateFailedError):
    # Restore semantically clears ``deleted_at``; it is an UPDATE, not a new
    # row. ``UpdateFailedError`` is the nearest typed middle-tier base in the
    # codebase. A dedicated ``RestoreFailedError`` in
    # ``superset/commands/exceptions.py`` would be more precise across the
    # entity rollouts but lives in already-merged infrastructure (#39977);
    # introducing it can be a cross-entity follow-up.
    message = _("Dataset could not be restored.")


class DatasetSoftDeletedTwinExistsError(CommandException):
    """A soft-deleted dataset holds the physical table the caller targets.

    Creation callers supply the dataset name for user-facing recovery guidance.
    Callers without a name retain the UUID and restore endpoint.
    """

    status = 422

    def __init__(self, dataset_uuid: str, dataset_name: str | None = None) -> None:
        if dataset_name is not None:
            super().__init__(
                _(
                    'Dataset "%(name)s" already exists in Recently Archived. '
                    "Restore it to use the existing dataset, or delete it permanently "
                    "before creating a new dataset with the same name.",
                    name=dataset_name,
                )
            )
            return
        super().__init__(
            _(
                "A soft-deleted dataset (uuid %(uuid)s) already references "
                "this table. Restore it via POST "
                "/api/v1/dataset/%(uuid)s/restore before creating a new "
                "dataset over this table, or use a different table name.",
                uuid=dataset_uuid,
            )
        )


class DatasetLogicalDuplicateError(CommandException):
    status = 422
    message = _(
        "Dataset cannot be restored because another active dataset already "
        "references the same physical table (same database, catalog, schema, "
        "and table name). Delete the duplicate or rename the table before "
        "restoring."
    )


class DatasetVersionRestoreDuplicateError(DatasetLogicalDuplicateError):
    """Version-restore variant of the logical-duplicate conflict.

    Unlike the trash restore, which only looks at active datasets, a
    version restore is also blocked by an archived dataset holding the
    table, so its wording must not promise that archiving the duplicate
    is enough. It subclasses the base error so existing conflict
    handling (``conflict_exc``, the MCP restore tool) still matches.
    """

    message = _(
        "Dataset cannot be restored because another dataset already "
        "references the same physical table (same database, catalog, schema, "
        "and table name). Rename the duplicate's table, or delete it "
        "permanently — an archived dataset still holds its table until "
        "then — before restoring."
    )

    def __init__(self, table_name: str | None = None) -> None:
        # Name the claimed table when the caller knows it, so the response
        # says exactly which identity is taken; without one keep the
        # generic class message.
        if table_name is not None:
            super().__init__(
                _(
                    "Dataset cannot be restored because table "
                    "'%(table_name)s' is already in use: another dataset "
                    "already references the same physical table (same "
                    "database, catalog, schema, and table name). Rename the "
                    "duplicate's table, or delete it permanently — an "
                    "archived dataset still holds its table until then — "
                    "before restoring.",
                    table_name=table_name,
                ),
            )
            return
        super().__init__()


class DatasetDeleteFailedError(DeleteFailedError):
    message = _("Datasets could not be deleted.")


class DatasetRefreshFailedError(UpdateFailedError):
    message = _("Dataset could not be updated.")


class DatasetSamplesFailedError(CommandInvalidError):
    message = _("Samples for dataset could not be retrieved.")


class DatasetForbiddenError(ForbiddenError):
    message = _("Changing this dataset is forbidden")


class DatasetImportError(ImportFailedError):
    message = _("Import dataset failed for an unknown reason")


class DatasetAccessDeniedError(ForbiddenError):
    message = _("You don't have access to this dataset.")


class DatasetRLSWriteRequiredError(ForbiddenError):
    """
    An import links a dataset to row level security rules the user can't manage.

    The message is built where the refusal is raised, and names who can run
    the import, so import error reporting adds no second recovery step.
    """

    includes_recovery = True


class DatasetDuplicateFailedError(CreateFailedError):
    message = _("Dataset could not be duplicated.")


class DatasetForbiddenDataURI(ImportRefusedError):  # noqa: N818
    """The bundle contains a forbidden ``data:`` URI.

    The import validation correctly rejected the payload, so this is a
    client-error (bad/forbidden input), not a server fault.
    """

    message = _("Data URI is not allowed.")


class WarmUpCacheTableNotFoundError(CommandException):
    status = 404
    message = _("The provided table was not found in the provided database")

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
import re
from typing import Any

from flask import current_app as app
from flask_babel import gettext as __
from jinja2 import TemplateError

from superset.commands.base import BaseCommand
from superset.commands.database.exceptions import (
    DatabaseNotFoundError,
    NoValidatorConfigFoundError,
    NoValidatorFoundError,
    ValidatorSQL400Error,
    ValidatorSQLError,
    ValidatorSQLUnexpectedError,
)
from superset.daos.database import DatabaseDAO
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetErrorException,
    SupersetSyntaxErrorException,
    SupersetTemplateException,
)
from superset.jinja_context import UndefinedTemplateFunctionException
from superset.models.core import Database
from superset.sql_validators import get_validator_by_name
from superset.sql_validators.base import BaseSQLValidator
from superset.sqllab.utils import render_and_authorize_sql
from superset.utils import core as utils

logger = logging.getLogger(__name__)


class ValidateSQLCommand(BaseCommand):
    def __init__(self, model_id: int, data: dict[str, Any]):
        self._properties = data.copy()
        self._model_id = model_id

    def run(self) -> list[dict[str, Any]]:
        """
        Validates a SQL statement

        :return: A List of SQLValidationAnnotation
        :raises: DatabaseNotFoundError, NoValidatorConfigFoundError
          NoValidatorFoundError, ValidatorSQLUnexpectedError, ValidatorSQLError
          ValidatorSQL400Error. Non-template errors from rendering or the access
          check propagate unchanged.
        """
        model, validator = self._load_model_and_validator()
        if not validator or not model:
            raise ValidatorSQLUnexpectedError()
        sql = self._properties["sql"]
        catalog = self._properties.get("catalog")
        schema = self._properties.get("schema")
        template_params = self._properties.get("template_params") or {}

        try:
            # Render the Jinja template once and check access on the rendered
            # text, then validate that same text (mirrors the SQL Lab execute
            # path). The ENABLE_TEMPLATE_PROCESSING feature flag is checked
            # within get_template_processor(), which returns
            # NoOpTemplateProcessor when disabled.
            sql = render_and_authorize_sql(model, sql, template_params, catalog, schema)
        except SupersetErrorException:
            # Typed Superset errors from rendering or the access check (access,
            # parse, OAuth2, errors raised by macros) keep their own status
            # and payload.
            raise
        except (
            TemplateError,
            SupersetSyntaxErrorException,
            SupersetTemplateException,
        ) as ex:
            # Template errors (e.g. syntax errors, undefined functions) are
            # problems with the query, so report them as validator errors.
            # Other errors (e.g. a database error during the access check, or
            # an exception a macro raises) propagate like on the other callers
            # of render_and_authorize_sql.
            raise self._to_validator_error(ex, validator) from ex

        try:
            timeout = app.config["SQLLAB_VALIDATION_TIMEOUT"]
            timeout_msg = f"The query exceeded the {timeout} seconds timeout."
            with utils.timeout(seconds=timeout, error_message=timeout_msg):
                errors = validator.validate(sql, catalog, schema, model)
            return [err.to_dict() for err in errors]
        except Exception as ex:
            raise self._to_validator_error(ex, validator) from ex

    def _to_validator_error(
        self, ex: Exception, validator: type[BaseSQLValidator]
    ) -> SupersetErrorException:
        """Turn an error from rendering or validating into a validator error."""
        if isinstance(ex, SupersetSyntaxErrorException):
            # Template syntax errors (e.g., invalid Jinja2 syntax, undefined variables)
            # These contain detailed error information including line numbers
            logger.warning(
                "Template syntax error during SQL validation",
                extra={"errors": [err.message for err in ex.errors]},
            )
            return ValidatorSQL400Error(ex.errors[0])
        if isinstance(ex, TemplateError):
            # A raw Jinja2 error, e.g. a malformed template parsed while
            # looking for partition macros before rendering. Report it like
            # the syntax errors above, with the line number when there is one.
            exception_type = type(ex).__name__
            logger.warning(
                "Template error during SQL validation",
                extra={"error_message": str(ex), "exception_type": exception_type},
            )
            return ValidatorSQL400Error(
                SupersetError(
                    message=f"Jinja2 template error ({exception_type}): {ex}",
                    error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                    level=ErrorLevel.ERROR,
                    extra={
                        "line": getattr(ex, "lineno", None),
                        "exception_type": exception_type,
                    },
                )
            )
        if isinstance(ex, SupersetTemplateException):
            if isinstance(ex, UndefinedTemplateFunctionException):
                # The user referenced an undefined Jinja function (e.g. a
                # dbt-style `ref(...)` macro Superset does not provide). This is
                # a user input mistake, not a system fault, so log at WARNING
                # without a traceback (mirrors the syntax error branch above and
                # the SQL Lab execute path in SqlQueryRenderImpl.render). The
                # client-facing response matches the generic template error.
                logger.warning(
                    "Undefined template function during SQL validation: %s", str(ex)
                )
            else:
                # Internal template processing errors (e.g., recursion,
                # unexpected failures)
                logger.error(
                    "Template processing error during SQL validation",
                    exc_info=ex,
                )
            return ValidatorSQL400Error(
                SupersetError(
                    message=__(
                        "Template processing failed: %(ex)s",
                        ex=str(ex),
                    ),
                    error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                    level=ErrorLevel.ERROR,
                )
            )
        logger.exception(ex)
        superset_error = SupersetError(
            message=__(
                "%(validator)s was unable to check your query.\n"
                "Please recheck your query.\n"
                "Exception: %(ex)s",
                validator=validator.name if validator else "",
                ex=ex,
            ),
            error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            level=ErrorLevel.ERROR,
        )
        # Return as a 400 if the database error message says we got a 4xx error
        if re.search(r"([\W]|^)4\d{2}([\W]|$)", str(ex)):
            return ValidatorSQL400Error(superset_error)
        return ValidatorSQLError(superset_error)

    def validate(self) -> None:
        self._load_model_and_validator()

    def _load_model_and_validator(
        self,
    ) -> tuple[Database, type[BaseSQLValidator]]:
        # Validate/populate model exists
        model = DatabaseDAO.find_by_id(self._model_id)
        if not model:
            raise DatabaseNotFoundError()

        spec = model.db_engine_spec
        validators_by_engine = app.config["SQL_VALIDATORS_BY_ENGINE"]
        if not validators_by_engine or spec.engine not in validators_by_engine:
            raise NoValidatorConfigFoundError(
                SupersetError(
                    message=__(
                        "no SQL validator is configured for %(engine_spec)s",
                        engine_spec=spec.engine,
                    ),
                    error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    level=ErrorLevel.ERROR,
                ),
            )
        validator_name = validators_by_engine[spec.engine]
        validator = get_validator_by_name(validator_name)
        if not validator:
            raise NoValidatorFoundError(
                SupersetError(
                    message=__(
                        "No validator named %(validator_name)s found "
                        "(configured for the %(engine_spec)s engine)",
                        validator_name=validator_name,
                        engine_spec=spec.engine,
                    ),
                    error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    level=ErrorLevel.ERROR,
                ),
            )
        return model, validator

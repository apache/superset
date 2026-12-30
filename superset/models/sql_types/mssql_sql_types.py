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

# pylint: disable=abstract-method
import uuid
from typing import Any, Callable, Optional

from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.sql.sqltypes import CHAR, String
from sqlalchemy.sql.visitors import Visitable
from sqlalchemy.types import TypeDecorator, TypeEngine

# _compiler_dispatch is defined to help with type compilation


class GenericString(String):
    """
    A string column that may be either VARCHAR or NVARCHAR, for example in a query
    result.

    Without the N prefix, SQL Server replaces the characters that are not in the
    database code page with "?". Only values that need the prefix get it, because
    comparing an indexed VARCHAR column with an NVARCHAR literal can scan the index.
    """

    def literal_processor(self, dialect: Dialect) -> Callable[[str], str]:
        process = super().literal_processor(dialect)

        def process_literal(value: str) -> str:
            return process(value) if value.isascii() else f"N{process(value)}"

        return process_literal

    def adapt(self, cls: type[TypeEngine[Any]], **kw: Any) -> TypeEngine[Any]:
        # The pyodbc dialect would replace this type with its own string type.
        return super().adapt(type(self), **kw)


class GUID(TypeDecorator):
    """
    A type for SQL Server's uniqueidentifier, stored as stringified UUIDs.
    """

    impl = CHAR

    @property
    def python_type(self) -> type[uuid.UUID]:
        """The Python type for this SQL type is `uuid.UUID`."""
        return uuid.UUID

    @classmethod
    def _compiler_dispatch(cls, _visitor: Visitable, **_kw: Any) -> str:
        """Return the SQL type for the GUID type, which is CHAR(36) in SQL Server."""
        return "CHAR(36)"

    def process_bind_param(self, value: str, dialect: Dialect) -> Optional[str]:
        """Prepare the UUID value for binding to the database."""
        if value is None:
            return None
        if not isinstance(value, uuid.UUID):
            return str(uuid.UUID(value))  # Convert to string UUID if needed
        return str(value)

    def process_result_value(
        self, value: Optional[str], dialect: Dialect
    ) -> Optional[uuid.UUID]:
        """Convert the string back to a UUID when retrieving from the database."""
        if value is None:
            return None
        return uuid.UUID(value)

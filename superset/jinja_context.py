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
"""Defines the templating context for SQL Lab"""

from __future__ import annotations

import copy
import logging
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache, partial, wraps
from typing import Any, cast, TYPE_CHECKING, TypedDict, Union

from flask import current_app, g, has_request_context, request
from flask_babel import gettext as _
from jinja2 import DebugUndefined, Environment, TemplateSyntaxError, UndefinedError
from jinja2.defaults import DEFAULT_FILTERS, DEFAULT_NAMESPACE, DEFAULT_TESTS
from jinja2.exceptions import SecurityError
from jinja2.sandbox import safe_range, SandboxedEnvironment
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.sql.expression import bindparam
from sqlalchemy.types import Date, DateTime, String

from superset import db, security_manager
from superset.commands.dataset.exceptions import (
    DatasetInvalidError,
    DatasetNotFoundError,
)
from superset.common.utils.time_range_utils import get_since_until_from_time_range
from superset.constants import LRU_CACHE_MAX_SIZE, NO_TIME_RANGE
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetParseError,
    SupersetSyntaxErrorException,
    SupersetTemplateEngineException,
    SupersetTemplateException,
)
from superset.extensions import feature_flag_manager
from superset.sql.parse import partition_macro_table, Table
from superset.superset_typing import Column, QueryObjectDict
from superset.utils import json
from superset.utils.class_utils import _Unset
from superset.utils.core import (
    AdhocFilterClause,
    convert_legacy_filters_into_adhoc,
    FilterOperator,
    get_user_email,
    get_user_id,
    get_username,
    merge_extra_filters,
    NO_VALUE_OPERATORS,
    PRESERVED_NO_VALUE_OPERATORS,
)
from superset.utils.dates import normalize_time_bound

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.sql_lab import Query
    from superset.security.guest_token import GuestToken

logger = logging.getLogger(__name__)

# The message for a template whose expressions or blocks are nested too deeply
# to be parsed or compiled.
TEMPLATE_NESTED_TOO_DEEPLY = "The template is nested too deeply to be processed"


def template_nested_too_deeply_message(ex: BaseException) -> str:
    """
    The message for a template nested too deeply to be parsed or compiled.

    It names the type of the exception the nesting raised, in the format of
    the other template error messages, so a caller that reports the message
    still shows which limit the template ran into.

    :param ex: The exception raised while parsing or compiling the template
    """
    return f"Jinja2 template error ({type(ex).__name__}): {TEMPLATE_NESTED_TOO_DEEPLY}"


class UndefinedTemplateFunctionException(SupersetTemplateException):
    """Raised when an undefined function-like Jinja identifier is encountered."""

    pass


NONE_TYPE = type(None).__name__
ALLOWED_TYPES = (
    NONE_TYPE,
    "bool",
    "str",
    "unicode",
    "int",
    "long",
    "float",
    "list",
    "dict",
    "tuple",
    "set",
    "TimeFilter",
    # SQLSafeList is a list subclass returned by the value macros when a
    # dialect is configured. It is intentionally kept out of COLLECTION_TYPES
    # below so it bypasses the json round-trip, which would otherwise rebuild
    # it as a plain list and discard its whole-container rendering.
    "SQLSafeList",
    # EscapedStr is the str subclass those macros return for an escaped string.
    "EscapedStr",
)
COLLECTION_TYPES = ("list", "dict", "tuple", "set")

# Type alias for JSON-native types
JsonValue = Union[
    str, int, float, bool, list["JsonValue"], dict[str, "JsonValue"], None
]


@lru_cache(maxsize=LRU_CACHE_MAX_SIZE)
def context_addons() -> dict[str, Any]:
    return current_app.config.get("JINJA_CONTEXT_ADDONS", {})


class Filter(TypedDict, total=False):
    op: str  # pylint: disable=C0103
    col: str
    val: Union[None, Any, list[Any]]
    escaped_val: Union[None, Any, list[Any]]


@dataclass
class TimeFilter:
    """
    Container for temporal filter.
    """

    from_expr: str | None
    to_expr: str | None
    time_range: str | None


class EscapedStr(str):
    """
    A string already rendered through the dialect's literal processor, which
    keeps the original value in ``raw``.

    It renders and compares as the escaped text, so interpolating it into a
    quoted SQL literal is safe. Consumers that apply their own quoting, such
    as the ``where_in`` filter, read ``raw`` so the value is quoted once.
    """

    raw: str

    def __new__(cls, escaped: str, raw: str) -> "EscapedStr":
        instance = super().__new__(cls, escaped)
        instance.raw = raw
        return instance

    def __reduce__(self) -> tuple[Any, ...]:
        return (EscapedStr, (str(self), self.raw))


class SQLSafeList(list[Any]):  # noqa: FURB189
    """
    A list of dialect-escaped values whose *whole-container* string
    rendering cannot re-introduce raw quote characters.

    Rendering a plain Python list in a Jinja template goes through
    ``str()``/``repr()``, which wraps every string element in fresh quote
    delimiters (and switches to double-quote delimiters when the element
    contains a single quote, emitting that single quote raw). Either way
    the rendered text can contain quote characters that were never
    escaped for SQL, so a template interpolating the list inside its own
    quotes -- e.g. ``LIKE '{{ filter.get('escaped_val') }}'`` -- could be
    broken out of even though every string leaf was individually escaped.
    This subclass renders as its (already-escaped) elements joined with
    ``", "``, with no additional delimiters, so every quote in the output
    is one the dialect's literal processor already escaped.
    """

    def __str__(self) -> str:
        return ", ".join(str(element) for element in self)

    __repr__ = __str__


class SQLSafeDict(dict[Any, Any]):  # noqa: FURB189
    """
    A dict of dialect-escaped keys and values whose *whole-container*
    string rendering cannot re-introduce raw quote characters. Mirrors
    :class:`SQLSafeList` for the mapping case.

    Keys are typically used for member lookups (for example
    ``{{ get_guest_user_attribute('tenant').id }}``) rather than
    interpolated into SQL directly, but a template can still render the
    whole dict -- and a key, like a value, may originate from data the
    caller does not fully control. Keys are therefore escaped the same
    way values are, through ``ExtraCache._escape_value``, so whole-dict
    rendering carries the same guarantee as whole-list rendering.
    """

    def __str__(self) -> str:
        return ", ".join(f"{key}: {value}" for key, value in self.items())

    __repr__ = __str__


def _normalize_postgresql_backslash_escapes(dialect: Dialect) -> None:
    """Correct a dialect instance's ``_backslash_escapes`` default in place so
    backslashes round-trip unchanged when the dialect is used to render
    literals without a live connection.

    A dialect built without a live connection (as ``Database.get_dialect()``
    does) defaults ``_backslash_escapes`` to ``True``, which would double
    every backslash even though every supported PostgreSQL version treats
    the backslash as a plain character by default
    (``standard_conforming_strings`` has been on since PostgreSQL 9.1). Left
    uncorrected, a value like ``C:\\Users`` would be rewritten to
    ``C:\\\\Users`` and silently fail to match the original value.

    DuckDB is in the same boat for a different reason: duckdb-engine
    subclasses the psycopg2 PostgreSQL dialect and inherits the class-level
    ``_backslash_escapes = True``, but unlike PostgreSQL it has no
    ``standard_conforming_strings`` knob, so the initialize-time probe that
    would turn the flag off never runs. DuckDB has no escape character at
    all, so the inherited default is simply wrong.

    Other dialects (for example MySQL/MariaDB, which do treat the backslash
    as an escape character) are left untouched.
    """
    if dialect.name in {"postgresql", "duckdb"}:
        dialect._backslash_escapes = False


class ExtraCache:
    """
    Dummy class that exposes a method used to store additional values used in
    calculation of query object cache keys.
    """

    # Regular expression for detecting the presence of templated methods which could
    # be added to the cache key.
    regex = re.compile(
        r"(\{\{|\{%)[^{}]*?("
        r"current_user_id\([^)]*\)|"
        r"current_username\([^)]*\)|"
        r"current_user_email\([^)]*\)|"
        r"current_user_rls_rules\([^)]*\)|"
        r"current_user_roles\([^)]*\)|"
        r"cache_key_wrapper\([^)]*\)|"
        r"url_param\([^)]*\)|"
        r"get_guest_user_attribute\([^)]*\)|"
        r"i18n\([^)]*\)"
        r")"
        r"[^{}]*?(\}\}|\%\})"
    )

    def __init__(  # pylint: disable=too-many-arguments
        self,
        extra_cache_keys: list[Any] | None = None,
        applied_filters: list[str] | None = None,
        removed_filters: list[str] | None = None,
        database: Database | None = None,
        dialect: Dialect | None = None,
        table: SqlaTable | None = None,
        query_context_filters: list[Any] | None = None,
    ):
        self.extra_cache_keys = extra_cache_keys
        self.applied_filters = applied_filters if applied_filters is not None else []
        self.removed_filters = removed_filters if removed_filters is not None else []
        self.database = database
        self.dialect = dialect
        self.table = table
        self.query_context_filters: list[Any] = query_context_filters or []

    def current_user_id(self, add_to_cache_keys: bool = True) -> int | None:
        """
        Return the user ID of the user who is currently logged in.

        :param add_to_cache_keys: Whether the value should be included in the cache key
        :returns: The user ID
        """

        if user_id := get_user_id():
            if add_to_cache_keys:
                self.cache_key_wrapper(user_id)
            return user_id
        return None

    def current_username(
        self, add_to_cache_keys: bool = True, escape_result: bool = True
    ) -> str | None:
        """
        Return the username of the user who is currently logged in.

        :param add_to_cache_keys: Whether the value should be included in the cache key
        :param escape_result: Should special characters in the result be escaped
        :returns: The username
        """

        if username := get_username():
            # The documented templating pattern interpolates this value into a
            # SQL literal, so apply the same dialect-specific escaping the other
            # viewer-controlled macros (url_param, get_guest_user_attribute) use,
            # keeping the identity macros consistent with their siblings.
            if escape_result:
                username = self._escape_value(username)
            if add_to_cache_keys:
                self.cache_key_wrapper(username)
            return username
        return None

    def current_user_email(
        self, add_to_cache_keys: bool = True, escape_result: bool = True
    ) -> str | None:
        """
        Return the email address of the user who is currently logged in.

        :param add_to_cache_keys: Whether the value should be included in the cache key
        :param escape_result: Should special characters in the result be escaped
        :returns: The user email address
        """

        if email_address := get_user_email():
            if escape_result:
                email_address = self._escape_value(email_address)
            if add_to_cache_keys:
                self.cache_key_wrapper(email_address)
            return email_address
        return None

    def current_user_roles(self, add_to_cache_keys: bool = True) -> list[str] | None:
        """
        Return the sorted list of roles of the user who is currently logged in.

        :param add_to_cache_keys: Whether the value should be included in the cache key
        :returns: List of role names
        """
        try:
            user_roles = sorted(
                [role.name for role in security_manager.get_user_roles()]
            )
            if not user_roles:
                return None
            if add_to_cache_keys:
                self.cache_key_wrapper(json.dumps(user_roles))
            return user_roles
        except SQLAlchemyError:
            # `get_user_roles()` lazy-loads roles from db.session, so a caught
            # DB error can leave it in "pending rollback" state. This runs
            # during SQL templating, upstream of the engine build that would
            # otherwise inherit the failed transaction. Narrower than the
            # blanket handler below so a non-DB failure (e.g. serializing the
            # roles for the cache key) never discards pending work.
            db.session.rollback()  # pylint: disable=consider-using-transaction
            return None
        except Exception:  # pylint: disable=broad-except
            return None

    def current_user_rls_rules(self) -> list[str] | None:
        """
        Return the row level security rules applied to the current user and dataset.
        """
        if not self.table:
            return None

        rls_rules = (
            sorted(
                [
                    rule["clause"]
                    for rule in security_manager.get_guest_rls_filters(self.table)
                ]
            )
            if security_manager.is_guest_user()
            else sorted(
                [rule.clause for rule in security_manager.get_rls_filters(self.table)]
            )
        )
        if not rls_rules:
            return None

        self.cache_key_wrapper(json.dumps(rls_rules))
        return rls_rules

    def cache_key_wrapper(self, key: Any) -> Any:
        """
        Adds values to a list that is added to the query object used for calculating a
        cache key.

        This is needed if the following applies:
            - Caching is enabled
            - The query is dynamically generated using a jinja template
            - A `JINJA_CONTEXT_ADDONS` or similar is used as a filter in the query

        :param key: Any value that should be considered when calculating the cache key
        :return: the original value ``key`` passed to the function
        """
        if self.extra_cache_keys is not None:
            self.extra_cache_keys.append(key)
        return key

    def url_param(
        self,
        param: str,
        default: str | None = None,
        add_to_cache_keys: bool = True,
        escape_result: bool = True,
    ) -> str | None:
        """
        Read a url or post parameter and use it in your SQL Lab query.

        When in SQL Lab, it's possible to add arbitrary URL "query string" parameters,
        and use those in your SQL code. For instance you can alter your url and add
        `?foo=bar`, as in `{domain}/sqllab?foo=bar`. Then if your query is
        something like SELECT * FROM foo = '{{ url_param('foo') }}', it will be parsed
        at runtime and replaced by the value in the URL.

        As you create a visualization form this SQL Lab query, you can pass parameters
        in the explore view as well as from the dashboard, and it should carry through
        to your queries.

        Default values for URL parameters can be defined in chart metadata by adding the
        key-value pair `url_params: {'foo': 'bar'}`

        :param param: the parameter to lookup
        :param default: the value to return in the absence of the parameter
        :param add_to_cache_keys: Whether the value should be included in the cache key
        :param escape_result: Should special characters in the result be escaped
        :returns: The URL parameters
        """

        # pylint: disable=import-outside-toplevel
        from superset.views.utils import get_form_data

        if has_request_context() and request.args.get(param):
            result = request.args.get(param, default)
        else:
            form_data, _ = get_form_data(checked=True)
            url_params = form_data.get("url_params") or {}
            result = url_params.get(param, default)
        # Escape the value regardless of its source (request args or form
        # data); both are interpolated into the rendered SQL.
        if result and escape_result:
            # use the dialect-specific literal rendering to escape the string
            result = self._escape_value(result)
        if add_to_cache_keys:
            self.cache_key_wrapper(result)
        return result

    def get_guest_user_attribute(
        self,
        attribute_name: str,
        default: JsonValue = None,
        add_to_cache_keys: bool = True,
        escape_result: bool = True,
    ) -> JsonValue:
        """
        Get a specific user attribute from guest user.

        This function retrieves attributes from the guest user token and supports
        all JSON-native types (string, number, boolean, array, object, null).

        Args:
            attribute_name: Name of the attribute to retrieve
            default: Default value if attribute not found (can be any JSON-native type)
            add_to_cache_keys: Whether the resolved value should be included in the
                cache key. The resolved value is keyed on every branch (including
                the default and null) so two principals whose tokens render
                different SQL never share a cache entry. Opting out is only safe
                when the value cannot affect the query results.
            escape_result: Escape string values (including strings nested inside
                lists and object values) through the database dialect's literal
                rendering so they are safe to interpolate into SQL, mirroring
                ``url_param``. Enabled by default; non-string JSON types are
                returned unchanged. Set to False for the raw value, in which case
                the template author is responsible for validating the value. Pass
                ``escape_result=False`` when piping a list-valued attribute
                through the ``where_in`` filter: ``where_in`` applies its own
                dialect-safe quoting, so leaving the default escaping on would
                escape each value twice.

        Returns:
            The attribute value from the guest user token, or the default value.
            Can be any JSON-native type: string, number, boolean, array, object, or
            null.

        Examples:
            {{ get_guest_user_attribute('department') }}  # Returns: "Engineering"
            {{ get_guest_user_attribute('is_admin') }}    # Returns: True
            {{ get_guest_user_attribute('permissions') }} # Returns: ["read", "write"]
            {{ get_guest_user_attribute('config') }}      # Returns: {"theme": "dark"}
            {{ get_guest_user_attribute('missing', 'default') }} # Returns: "default"
            full_name IN {{ get_guest_user_attribute('names', escape_result=False)
                |where_in }}
        """

        result: JsonValue = default
        # The macro only applies to guest users (embedded). is_guest_user()
        # handles the feature-flag and request-context checks internally.
        if security_manager.is_guest_user():
            token: GuestToken = g.user.guest_token
            user_attributes: dict[str, JsonValue] = (
                token.get("user", {}).get("attributes") or {}
            )
            result = user_attributes.get(attribute_name, default)

        if add_to_cache_keys:
            # Key the resolved value on every branch (attribute, default, or
            # null); a guest whose attribute is absent renders different SQL
            # than one whose attribute is set, so both must contribute to the
            # cache key. json.dumps gives a stable serialization for all
            # JSON-native types.
            cache_value = json.dumps(result, sort_keys=True)
            self.cache_key_wrapper(
                f"guest_user_attribute:{attribute_name}:{cache_value}"
            )
        # Guest attributes (and caller-supplied defaults) are interpolated into
        # the rendered SQL, so escape strings with the dialect's literal
        # rendering by default, mirroring url_param. Non-string JSON types pass
        # through.
        if escape_result:
            result = self._escape_value(result)
        return result

    def filter_values(
        self,
        column: str,
        default: str | None = None,
        remove_filter: bool = False,
        escape_result: bool = True,
    ) -> list[Any]:
        """Gets a values for a particular filter as a list

        This is useful if:
            - you want to use a filter component to filter a query where the name of
             filter component column doesn't match the one in the select statement
            - you want to have the ability for filter inside the main query for speed
            purposes

        For list membership, pipe the result through the ``where_in`` filter,
        which renders the values with the dialect's own quoting::

            SELECT action, count(*) as times
            FROM logs
            WHERE action IN {{ filter_values('action_type') | where_in }}
            GROUP BY action

        :param column: column/filter name to lookup
        :param default: default value to return if there's no matching columns
        :param remove_filter: When set to true, mark the filter as processed,
            removing it from the outer query. Useful when a filter should
            only apply to the inner query
        :param escape_result: Render each returned string value through the
            database dialect's literal processor so it is safe to interpolate
            directly into a quoted SQL literal, like the sibling value macros
            (``url_param``, ``current_username``, ``get_guest_user_attribute``).
            Enabled by default. The ``where_in`` filter reads the original value
            of an escaped string, so piping the result through it still quotes
            each value once. Set it to ``False`` only when the raw values are
            needed for a non-SQL use.
        :return: returns a list of filter values
        """
        return_val: list[Any] = []
        was_removed = column in self.removed_filters
        was_applied = column in self.applied_filters
        filters = self.get_filters(column, remove_filter, escape_result=False)
        if filters and all(
            flt.get("op") in PRESERVED_NO_VALUE_OPERATORS
            and flt.get("val") in (None, "", [])
            for flt in filters
        ):
            # ``get_filters`` marked the column as applied (and, with
            # ``remove_filter``, removed), but there is no value here for
            # the template to apply in its place. Undo that marking so
            # these filters stay on the outer query, unless an earlier
            # macro call already marked the column.
            if not was_removed and column in self.removed_filters:
                self.removed_filters.remove(column)
            if not was_applied and column in self.applied_filters:
                self.applied_filters.remove(column)
        for flt in filters:
            val = flt.get("val")
            if isinstance(val, list):
                return_val.extend(val)
            elif val not in (None, ""):
                return_val.append(val)

        if (not return_val) and default:
            # If no values are found, return the default provided.
            return_val = [default]

        if escape_result and return_val:
            # Render through the dialect's literal processor, consistent with
            # the sibling value macros. _escape_value returns a SQLSafeList of
            # EscapedStr so the whole container renders without re-introducing
            # raw delimiters, and ``where_in`` can still quote the raw values
            # once; without a configured dialect it returns the list unchanged.
            return self._escape_value(return_val)
        return return_val

    def _escape_value(self, val: Any) -> Any:
        """Return a dialect-quoted form of ``val`` suitable for direct SQL
        interpolation. When no dialect is configured the value is returned
        unchanged so callers see the raw value as before.

        Strings are rendered through the dialect compiler's
        ``render_literal_value`` (with the surrounding quotes stripped),
        which applies dialect-specific escaping beyond quote doubling; in
        particular, MySQL/MariaDB treat the backslash as an escape
        character, so backslashes are doubled there to prevent a trailing
        ``\\'`` from re-opening the string literal. Dialects whose escaping
        mode cannot be introspected without a live connection err on the
        side of over-escaping, which can distort a backslash-containing
        value but can never widen the query.

        PostgreSQL is special-cased via ``_normalize_postgresql_backslash_escapes``
        to restore parity with PostgreSQL's default configuration, while
        MySQL/MariaDB keep the stricter, backslash-doubling behavior above.

        Lists are processed element-wise and dict keys/values recursively,
        so strings nested inside JSON structures are also escaped. Non-string
        leaf values are left as-is.

        Lists and dicts are returned as :class:`SQLSafeList` /
        :class:`SQLSafeDict` rather than plain ``list``/``dict``: Jinja
        renders a whole container through ``str()``/``repr()``, which
        wraps string elements in fresh quote delimiters that were never
        escaped, so even a fully-escaped container could re-introduce raw
        quotes when interpolated as a whole. The safe subclasses render
        without adding such delimiters, while still comparing equal to
        (and behaving like) their plain built-in counterparts everywhere
        else.
        """
        if not self.dialect:
            return val
        if isinstance(val, str):
            compiler = self.dialect.statement_compiler(self.dialect, None)
            _normalize_postgresql_backslash_escapes(compiler.dialect)
            return EscapedStr(compiler.render_literal_value(val, String())[1:-1], val)
        if isinstance(val, list):
            return SQLSafeList(self._escape_value(v) for v in val)
        if isinstance(val, dict):
            return SQLSafeDict(
                (self._escape_value(k), self._escape_value(v)) for k, v in val.items()
            )
        return val

    def get_filters(
        self, column: str, remove_filter: bool = False, escape_result: bool = True
    ) -> list[Filter]:
        """Get the filters applied to the given column. In addition
           to returning values like the filter_values function
           the get_filters function returns the operator specified in the explorer UI.

        When a SQL dialect is available, string values in ``val`` are rendered
        through the dialect's literal processor (like ``filter_values``), so
        interpolating them into a quoted SQL literal is safe. The ``where_in``
        filter reads the original value of an escaped string, so piping
        ``val`` through it still quotes each value once. ``escaped_val``
        carries the same escaped form and is kept for existing templates.
        Pass ``escape_result=False`` to get the raw values in ``val``.

        This is useful if:
            - you want to handle more than the IN operator in your SQL clause
            - you want to handle generating custom SQL conditions for a filter
            - you want to have the ability for filter inside the main query for speed
            purposes

        Always use the ``where_in`` filter for list membership rather than
        building SQL by hand. The filter renders values with dialect-safe quoting
        (via SQLAlchemy's ``literal_binds`` compilation) instead of interpolating
        them directly into the SQL string.

        .. warning::

            Do not manually escape filter values (for example, with
            ``replace("'", "''")``). Hand-rolled escaping is error-prone and easy
            to get wrong across dialects. Rely on the ``where_in`` filter so values
            are quoted safely by the engine.

        Usage example::


            WITH RECURSIVE
                superiors(employee_id, manager_id, full_name, level, lineage) AS (
                SELECT
                    employee_id,
                    manager_id,
                    full_name,
                1 as level,
                employee_id as lineage
                FROM
                    employees
                WHERE
                1=1
                {# Render a blank line #}
                {%- for filter in get_filters('full_name', remove_filter=True) -%}
                {%- if filter.get('op') == 'IN' -%}
                    AND
                    full_name IN {{ filter.get('val')|where_in }}
                {%- endif -%}
                {%- if filter.get('op') == 'LIKE' -%}
                    AND
                    full_name LIKE '{{ filter.get('escaped_val') }}'
                {%- endif -%}
                {%- endfor -%}
                UNION ALL
                    SELECT
                        e.employee_id,
                        e.manager_id,
                        e.full_name,
                s.level + 1 as level,
                s.lineage
                    FROM
                        employees e,
                    superiors s
                    WHERE s.manager_id = e.employee_id
            )


            SELECT
                employee_id, manager_id, full_name, level, lineage
            FROM
                superiors
            order by lineage, level

        :param column: column/filter name to lookup
        :param remove_filter: When set to true, mark the filter as processed,
            removing it from the outer query. Useful when a filter should
            only apply to the inner query
        :param escape_result: Escape string values in ``val`` through the
            dialect's literal processor. Enabled by default.
        :return: returns a list of filters
        """
        # pylint: disable=import-outside-toplevel
        from superset.views.utils import get_form_data

        form_data, _ = get_form_data(checked=True)
        convert_legacy_filters_into_adhoc(form_data)
        merge_extra_filters(form_data)

        filters: list[Filter] = []

        for flt in form_data.get("adhoc_filters", []):
            val: Union[Any, list[Any]] = flt.get("comparator")
            op: str = flt["operator"].upper() if flt.get("operator") else None  # type: ignore
            if (
                flt.get("expressionType") == "SIMPLE"
                and flt.get("clause") == "WHERE"
                and flt.get("subject") == column
                and (val not in (None, "", []) or op in NO_VALUE_OPERATORS)
            ):
                if remove_filter:
                    if column not in self.removed_filters:
                        self.removed_filters.append(column)
                if column not in self.applied_filters:
                    self.applied_filters.append(column)

                if op in (
                    FilterOperator.IN,
                    FilterOperator.NOT_IN,
                ) and not isinstance(val, list):
                    val = [val]

                filters.append(self._filter_entry(op, column, val, escape_result))

        # Drill-to-detail queries send filters in native {col, op, val} format
        # rather than adhoc_filters, so get_form_data() above finds nothing.
        # query_context_filters carries those native filters from
        # template_kwargs["filter"], already available in the Jinja context.
        # Only consult them when adhoc_filters produced no match to avoid
        # duplicating entries for aggregated queries where both formats exist.
        if not filters:
            filters = self._get_filters_from_query_context(
                column, remove_filter, escape_result
            )

        return filters

    def _get_filters_from_query_context(
        self, column: str, remove_filter: bool, escape_result: bool = True
    ) -> list[Filter]:
        filters: list[Filter] = []
        for flt in self.query_context_filters:
            col = flt.get("col")
            val = flt.get("val")
            op = (flt.get("op") or FilterOperator.IN).upper()
            if col != column or (val is None and op not in NO_VALUE_OPERATORS):
                continue
            if op in (
                FilterOperator.IN,
                FilterOperator.NOT_IN,
            ) and not isinstance(val, list):
                val = [val]
            if remove_filter and column not in self.removed_filters:
                self.removed_filters.append(column)
            if column not in self.applied_filters:
                self.applied_filters.append(column)
            filters.append(self._filter_entry(op, column, val, escape_result))
        return filters

    def _filter_entry(
        self, op: str, column: str, val: Any, escape_result: bool
    ) -> Filter:
        entry: Filter = {"op": op, "col": column, "val": val}
        if self.dialect:
            entry["escaped_val"] = self._escape_value(val)
            if escape_result:
                entry["val"] = entry["escaped_val"]
        return entry

    # pylint: disable=too-many-arguments
    def _normalize_time_filter_bounds(
        self,
        start: datetime | None,
        end: datetime | None,
        column: str | None,
        target_type: str | None,
    ) -> tuple[datetime | None, datetime | None]:
        """Normalize explicit offsets while retaining the macro's naive bounds."""
        if self.table:
            time_col = next(
                (
                    col
                    for col in self.table.columns
                    if col.column_name == (column or self.table.main_dttm_col)
                ),
                None,
            )
            adjusted = self.table.adjust_time_bounds(
                start, end, time_col, target_type=target_type
            )
            return (
                adjusted[0]
                if start is not None and start.utcoffset() is not None
                else start,
                adjusted[1] if end is not None and end.utcoffset() is not None else end,
            )
        sql_type = (
            self.database.db_engine_spec.get_sqla_column_type(target_type)
            if self.database and target_type
            else None
        )
        is_date = isinstance(sql_type, Date) and not isinstance(sql_type, DateTime)
        return (
            normalize_time_bound(start, is_date=is_date) if start is not None else None,
            normalize_time_bound(end, is_date=is_date) if end is not None else None,
        )

    def get_time_filter(
        self,
        column: str | None = None,
        default: str | None = None,
        target_type: str | None = None,
        strftime: str | None = None,
        remove_filter: bool = False,
    ) -> TimeFilter:
        """Get the time filter with appropriate formatting,
        either for a specific column, or whichever time range is being emitted
        from a dashboard.

        :param column: Name of the temporal column. Leave undefined to reference the
            time range from a Dashboard Native Time Range filter (when present).
        :param default: The default value to fall back to if the time filter is
            not present, or has the value `No filter`
        :param target_type: The target temporal type as recognized by the target
            database (e.g. `TIMESTAMP`, `DATE` or `DATETIME`). If `column` is defined,
            the format will default to the type of the column. This is used to produce
            the format of the `from_expr` and `to_expr` properties of the returned
            `TimeFilter` object.
        :param strftime: format using the `strftime` method of `datetime`. When defined
            `target_type` will be ignored.
        :param remove_filter: When set to true, mark the filter as processed,
            removing it from the outer query. Useful when a filter should
            only apply to the inner query.
        :return: The corresponding time filter.
        """
        # pylint: disable=import-outside-toplevel
        from superset.views.utils import get_form_data

        form_data, _ = get_form_data(checked=True)
        convert_legacy_filters_into_adhoc(form_data)
        merge_extra_filters(form_data)
        time_range = form_data.get("time_range")
        if column:
            flt: AdhocFilterClause | None = next(
                (
                    flt
                    for flt in form_data.get("adhoc_filters", [])
                    # ``.get`` rather than subscripting, as ``get_filters``
                    # above does: a custom-SQL filter carries neither key, and
                    # ``AdhocFilterClause`` marks both optional.
                    if flt.get("operator") == FilterOperator.TEMPORAL_RANGE
                    and flt.get("subject") == column
                ),
                None,
            )
            if flt:
                if remove_filter:
                    if column not in self.removed_filters:
                        self.removed_filters.append(column)
                if column not in self.applied_filters:
                    self.applied_filters.append(column)

                time_range = cast(str, flt["comparator"])
                if not target_type and self.table:
                    target_type = self.table.columns_types.get(column)

        time_range = time_range or NO_TIME_RANGE
        if time_range == NO_TIME_RANGE and default:
            time_range = default
        from_expr, to_expr = self._resolve_since_until(time_range)
        from_expr, to_expr = self._normalize_time_filter_bounds(
            from_expr, to_expr, column, target_type
        )

        def _format_dttm(dttm: datetime | None) -> str | None:
            if strftime and dttm:
                return dttm.strftime(strftime)
            return (
                self.database.db_engine_spec.convert_dttm(target_type or "", dttm)
                if self.database and dttm
                else None
            )

        return TimeFilter(
            from_expr=_format_dttm(from_expr),
            to_expr=_format_dttm(to_expr),
            time_range=time_range,
        )

    @staticmethod
    def _resolve_since_until(
        time_range: str,
    ) -> tuple[datetime | None, datetime | None]:
        # A ValueError from the date parser (e.g. a deeply nested expression)
        # must surface as a handled template error instead of escaping the
        # render as a 500.
        try:
            return get_since_until_from_time_range(time_range)
        except ValueError as ex:
            raise SupersetTemplateException(str(ex)) from ex


def _restore_escaped(original: Any, detached: Any) -> Any:
    """
    Re-apply the escaped-string and safe-container types that a JSON round
    trip drops, walking ``original`` and its JSON copy ``detached`` together.
    Values keep their JSON-detached content; only the types are restored, so
    ``where_in`` can still read the raw value of an escaped string. Where the
    two structures do not line up, the detached value is returned unchanged.
    """
    if isinstance(original, EscapedStr) and isinstance(detached, str):
        return EscapedStr(detached, original.raw)
    if (
        isinstance(original, (list, tuple))
        and isinstance(detached, list)
        and len(original) == len(detached)
    ):
        items = [
            _restore_escaped(o, d) for o, d in zip(original, detached, strict=True)
        ]
        return SQLSafeList(items) if isinstance(original, SQLSafeList) else items
    if (
        isinstance(original, dict)
        and isinstance(detached, dict)
        and len(original) == len(detached)
    ):
        mapping = {
            key: _restore_escaped(o, d)
            for key, o, d in zip(
                detached, original.values(), detached.values(), strict=True
            )
        }
        return SQLSafeDict(mapping) if isinstance(original, SQLSafeDict) else mapping
    return detached


def safe_proxy(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    return_value = func(*args, **kwargs)
    value_type = type(return_value).__name__
    if value_type not in ALLOWED_TYPES:
        raise SupersetTemplateException(
            _(
                "Unsafe return type for function %(func)s: %(value_type)s",
                func=func.__name__,
                value_type=value_type,
            )
        )
    if value_type in COLLECTION_TYPES:
        try:
            return_value = _restore_escaped(
                return_value, json.loads(json.dumps(return_value))
            )
        except TypeError as ex:
            raise SupersetTemplateException(
                _(
                    "Unsupported return value for method %(name)s",
                    name=func.__name__,
                )
            ) from ex

    return return_value


def validate_context_types(context: dict[str, Any]) -> dict[str, Any]:
    for key in context:
        arg_type = type(context[key]).__name__
        if arg_type not in ALLOWED_TYPES and key not in context_addons():
            if arg_type == "partial" and context[key].func.__name__ == "safe_proxy":
                continue
            raise SupersetTemplateException(
                _(
                    "Unsafe template value for key %(key)s: %(value_type)s",
                    key=key,
                    value_type=arg_type,
                )
            )
        if arg_type in COLLECTION_TYPES:
            try:
                context[key] = json.loads(json.dumps(context[key]))
            except TypeError as ex:
                raise SupersetTemplateException(
                    _("Unsupported template value for key %(key)s", key=key)
                ) from ex

    return context


def validate_template_context(
    engine: str | None, context: dict[str, Any]
) -> dict[str, Any]:
    if engine and engine in context:
        # validate engine context separately to allow for engine-specific methods
        engine_context = validate_context_types(context.pop(engine))
        valid_context = validate_context_types(context)
        valid_context[engine] = engine_context
        return valid_context

    return validate_context_types(context)


class WhereInMacro:  # pylint: disable=too-few-public-methods
    def __init__(self, dialect: Dialect):
        # Without this, a PostgreSQL value like ``C:\Users`` would render as
        # ``C:\\Users`` and silently fail to match the original value; see
        # ``_normalize_postgresql_backslash_escapes`` for the full rationale.
        _normalize_postgresql_backslash_escapes(dialect)
        self.dialect = dialect

    def __call__(
        self,
        values: list[Any],
        mark: str | None = None,
        default_to_none: bool = False,
    ) -> str | None:
        """
        Given a list of values, build a parenthesis list suitable for an IN expression.

            >>> from sqlalchemy.dialects import mysql
            >>> where_in = WhereInMacro(dialect=mysql.dialect())
            >>> where_in([1, "Joe's", 3])
            (1, 'Joe''s', 3)

        The `default_to_none` parameter is used to determine the return value when the
        list of values is empty:
            - If `default_to_none` is `False` (default), the return value is ().
            - If `default_to_none` is `True`, the return value is `None`.
        """
        # An EscapedStr is already escaped for interpolation; bind its original
        # value so the literal is quoted once.
        binds = [
            bindparam(
                f"value_{i}", value.raw if isinstance(value, EscapedStr) else value
            )
            for i, value in enumerate(values)
        ]
        string_representations = [
            str(
                bind.compile(
                    dialect=self.dialect, compile_kwargs={"literal_binds": True}
                )
            )
            for bind in binds
        ]
        joined_values = ", ".join(string_representations)
        # The macro returns literal SQL, not a DBAPI parameterized statement.
        # Undo only the compiler's percent escaping, as compile_sqla_query does;
        # SQL Lab executes the rendered query without a parameters object.
        if self.dialect.identifier_preparer._double_percents:  # pylint: disable=protected-access
            joined_values = joined_values.replace("%%", "%")
        result = (
            f"({joined_values})" if (joined_values or not default_to_none) else None
        )

        if mark and result:
            result += (
                "\n-- WARNING: the `mark` parameter was removed from the `where_in` "
                "macro for security reasons\n"
            )

        return result


def to_datetime(
    value: str | None, format: str = "%Y-%m-%d %H:%M:%S"
) -> datetime | None:
    """
    Parses a string into a datetime object.

    :param value: the string to parse.
    :param format: the format to parse the string with.
    :returns: the parsed datetime object.
    :raises ValueError: If the value is not a string or does not match the format
    """
    if value is None or value == "":
        return None

    if not isinstance(value, str):
        raise ValueError(f"to_datetime expects a string, got {type(value).__name__}")

    # This value might come from a macro that could be including wrapping quotes
    value = value.strip("'\"")
    return datetime.strptime(value, format)


class SupersetSandboxedEnvironment(SandboxedEnvironment):
    """
    Sandbox that denies attribute access to the base environment/template
    classes and to the internals of ``functools.partial`` objects, none of
    which templates need. Calling such objects is unaffected; only attribute
    access is denied.
    """

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:
        if attr in {"environment_class", "template_class"}:
            return False
        if isinstance(obj, partial):
            return False
        return super().is_safe_attribute(obj, attr, value)


class OpaqueTemplateError(Exception):
    """A template used a value that discovery rendering must not evaluate."""


def _raise_opaque(*args: Any, **kwargs: Any) -> Any:
    raise OpaqueTemplateError()


class _OpaqueValue:
    """Stand-in for a macro or context function during discovery rendering.

    Any use (call, attribute, item, iteration, truth, comparison, arithmetic or
    string conversion) raises ``OpaqueTemplateError`` instead of running it.
    """

    __slots__ = ()

    def __getattribute__(self, name: str) -> Any:
        # Every attribute, including existing ones such as ``__class__`` that
        # the sandbox would otherwise describe in an undefined by type name.
        raise OpaqueTemplateError(name)


for _method in (
    "__abs__",
    "__add__",
    "__bool__",
    "__call__",
    "__contains__",
    "__eq__",
    "__float__",
    "__floordiv__",
    "__format__",
    "__ge__",
    "__getitem__",
    "__gt__",
    "__hash__",
    "__index__",
    "__int__",
    "__invert__",
    "__iter__",
    "__le__",
    "__len__",
    "__lt__",
    "__mod__",
    "__mul__",
    "__ne__",
    "__neg__",
    "__pos__",
    "__pow__",
    "__radd__",
    "__repr__",
    "__reversed__",
    "__rfloordiv__",
    "__rmod__",
    "__rmul__",
    "__round__",
    "__rpow__",
    "__rsub__",
    "__rtruediv__",
    "__str__",
    "__sub__",
    "__truediv__",
):
    setattr(_OpaqueValue, _method, _raise_opaque)

# Global functions that are deterministic and touch no database. ``lipsum``
# is random, so it is stubbed like a macro.
_DISCOVERY_GLOBALS = {
    name: value for name, value in DEFAULT_NAMESPACE.items() if name != "lipsum"
} | {"range": safe_range}
# ``random`` could pick a different value than execution does.
_DISCOVERY_FILTERS = {
    name: value for name, value in DEFAULT_FILTERS.items() if name != "random"
}
_SCALAR_TYPES = (str, int, float, bool, type(None))


def _reject_opaque_arguments(func: Callable[..., Any]) -> Callable[..., Any]:
    """Make a filter or test opaque when it is given a stub, which it could
    otherwise inspect (``isinstance``) without using it."""

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if any(isinstance(arg, _OpaqueValue) for arg in (*args, *kwargs.values())):
            raise OpaqueTemplateError()
        return func(*args, **kwargs)

    return wrapper


def _is_plain_data(value: Any) -> bool:
    """Whether a value is JSON-like data that renders the same every time."""
    if type(value) in _SCALAR_TYPES:
        return True
    if type(value) in (list, tuple):
        return all(_is_plain_data(item) for item in value)
    if type(value) is set:
        return all(type(item) in _SCALAR_TYPES for item in value)
    if type(value) is dict:
        return all(
            type(key) in _SCALAR_TYPES and _is_plain_data(item)
            for key, item in value.items()
        )
    return False


def _plain_result(func: Callable[..., Any]) -> Callable[..., Any]:
    """Stub a custom filter's result unless it is plain data.

    A result such as ``to_datetime``'s ``datetime`` has methods that read the
    clock (``now``, ``today``), so a template could branch on them differently
    in discovery and execution.
    """

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = func(*args, **kwargs)
        return result if _is_plain_data(result) else _OpaqueValue()

    return wrapper


def _discovery_value(value: Any) -> Any:
    """Keep plain data and request-only filter readers; stub everything else.

    A value mixing data with callables, such as the engine macro namespace, is
    stubbed whole: execution keeps that namespace across renders, so a template
    can change it, and only plain data is copied fresh for every render.
    """
    if _is_plain_data(value):
        return copy.deepcopy(value)
    if (
        isinstance(value, partial)
        and value.func is safe_proxy
        and len(value.args) == 1
        and not value.keywords
        and getattr(value.args[0], "__func__", None)
        in (
            # Read the request's filters and URL parameters only; no warehouse
            # or viewer data. Their removal bookkeeping is the caller's state.
            ExtraCache.cache_key_wrapper,
            ExtraCache.filter_values,
            ExtraCache.get_filters,
            ExtraCache.url_param,
        )
    ):
        return value
    return _OpaqueValue()


# Keyword arguments ``BaseTemplateProcessor.__init__`` takes for itself rather
# than passing through ``set_context``, so a template param with one of these
# names is never exposed as a Jinja variable in the render context. A
# define/repoint access check renders the SQL with the submitted
# ``template_params``; dropping these first keeps that render matching execution
# (see ``template_params_for_access_check``). ``database``, ``query`` and
# ``table`` are positional-only there, so params with those names are ordinary
# template variables and are not listed.
RESERVED_TEMPLATE_PARAM_NAMES: frozenset[str] = frozenset(
    {
        "extra_cache_keys",
        "removed_filters",
        "applied_filters",
    }
)


class BaseTemplateProcessor:
    """
    Base class for database-specific jinja context
    """

    engine: str | None = None

    # pylint: disable=too-many-arguments
    def __init__(
        self,
        database: "Database",
        query: "Query" | None = None,
        table: "SqlaTable" | None = None,
        /,
        extra_cache_keys: list[Any] | None = None,
        removed_filters: list[str] | None = None,
        applied_filters: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        self._database = database
        self._query = query
        self._allowed_partition_tables: frozenset[Table] | None = None
        self._schema = None
        if query and query.schema:
            self._schema = query.schema
        elif table:
            self._schema = table.schema
        self._catalog = None
        if query and query.catalog:
            self._catalog = query.catalog
        elif table:
            self._catalog = table.catalog
        self._table = table
        self._extra_cache_keys = extra_cache_keys
        self._applied_filters = applied_filters
        self._removed_filters = removed_filters
        self._context: dict[str, Any] = {}
        self.env: Environment = SupersetSandboxedEnvironment(undefined=DebugUndefined)
        self.set_context(**kwargs)

        # custom filters
        self.env.filters["where_in"] = WhereInMacro(database.get_dialect())
        self.env.filters["to_datetime"] = to_datetime

    def set_context(self, /, **kwargs: Any) -> None:
        self._context.update(kwargs)
        self._context.update(context_addons())

    def set_default_location(self, catalog: str | None, schema: str | None) -> None:
        """
        Set the catalog and schema that macros resolve unqualified table names
        against (e.g. ``latest_partition('t')``).

        Callers without a ``Query`` pass the catalog and schema the request runs
        in, so a macro reads the same table the access check qualified. These
        are not constructor arguments because constructor keyword arguments are
        template variables.

        :param catalog: The catalog the request runs in
        :param schema: The schema the request runs in
        """
        self._catalog = catalog
        self._schema = schema

    def set_allowed_partition_tables(self, tables: Collection[Table] | None) -> None:
        """
        Restrict the tables partition macros (e.g. ``latest_partition``) may read.

        When set, partition macros may only read these tables, spelled as
        ``process_jinja_sql`` reads them from the template; a macro call on any
        other table raises ``SupersetParseError`` instead of querying it, unless
        the user can access the whole database. ``None`` leaves the macros
        unrestricted. Like ``set_default_location``, this is not a constructor
        argument, so template processors with their own ``__init__`` need no
        change to support it.

        :param tables: The tables partition macros may read, or ``None``
        """
        self._allowed_partition_tables = None if tables is None else frozenset(tables)

    def get_context(self) -> dict[str, Any]:
        """
        Returns the current template context.
        """
        return self._context.copy()

    def get_template_context(self, /, **kwargs: Any) -> dict[str, Any]:
        """
        Build the validated context used to render a template.

        Split out from ``process_template`` so that validation paths which
        render a pre-parsed template (``superset.sql.parse.process_jinja_sql``)
        use exactly the same context as execution, keeping the validated SQL
        identical to the executed SQL.
        """
        kwargs.update(self._context)
        return validate_template_context(self.engine, kwargs)

    def process_template(self, sql: str, /, **kwargs: Any) -> str:
        """Processes a sql template

        >>> sql = "SELECT '{{ datetime(2017, 1, 1).isoformat() }}'"
        >>> process_template(sql)
        "SELECT '2017-01-01T00:00:00'"
        """
        try:
            template = self.env.from_string(sql)
        except (
            TemplateSyntaxError,
            SecurityError,
            UndefinedError,
            UnicodeError,
            UnicodeDecodeError,
            UnicodeEncodeError,
        ) as ex:
            error_msg = str(ex)
            exception_type = type(ex).__name__

            message = f"Jinja2 template error ({exception_type}): {error_msg}"

            line_number = getattr(ex, "lineno", None)

            logger.warning(
                "Jinja2 template client error",
                extra={
                    "error_message": error_msg,
                    "template_snippet": sql[:200] if sql else None,
                    "template_length": len(sql) if sql else 0,
                    "line_number": line_number,
                    "error_type": "CLIENT_TEMPLATE_ERROR",
                    "exception_type": exception_type,
                },
                exc_info=False,
            )

            error = SupersetError(
                message=message,
                error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                level=ErrorLevel.ERROR,
                extra={
                    "template": sql[:500],
                    "line": line_number,
                    "exception_type": exception_type,
                },
            )

            raise SupersetSyntaxErrorException([error]) from ex
        except (RecursionError, SyntaxError) as ex:
            # Expressions nested too deeply for the parser (``RecursionError``)
            # or blocks nested too deeply for the Python code jinja generates
            # from the template (``SyntaxError``: Python's limits on
            # indentation levels and on nested blocks). These are the
            # template's doing; any other ``SyntaxError`` in generated code is
            # the engine's.
            if isinstance(ex, SyntaxError) and not str(ex.msg).startswith("too many"):
                logger.error(
                    "Jinja2 template server error",
                    extra={
                        "error_message": str(ex),
                        "template_snippet": sql[:200] if sql else None,
                        "template_length": len(sql) if sql else 0,
                        "error_type": "SERVER_TEMPLATE_ERROR",
                        "exception_type": type(ex).__name__,
                    },
                    exc_info=True,
                )
                raise SupersetTemplateEngineException(
                    f"Internal Jinja2 template error ({type(ex).__name__}): {ex}"
                ) from ex
            logger.warning(
                "Jinja2 template client error",
                extra={
                    "error_message": str(ex),
                    "template_snippet": sql[:200] if sql else None,
                    "template_length": len(sql) if sql else 0,
                    "error_type": "CLIENT_TEMPLATE_ERROR",
                    "exception_type": type(ex).__name__,
                },
                exc_info=False,
            )
            raise SupersetTemplateException(
                template_nested_too_deeply_message(ex)
            ) from ex
        except Exception as ex:
            error_msg = str(ex)
            exception_type = type(ex).__name__

            message = f"Internal Jinja2 template error ({exception_type}): {error_msg}"

            logger.error(
                "Jinja2 template server error",
                extra={
                    "error_message": error_msg,
                    "template_snippet": sql[:200] if sql else None,
                    "template_length": len(sql) if sql else 0,
                    "error_type": "SERVER_TEMPLATE_ERROR",
                    "exception_type": exception_type,
                },
                exc_info=True,
            )

            raise SupersetTemplateEngineException(message) from ex

        context = self.get_template_context(**kwargs)

        try:
            return template.render(context)
        except RecursionError as ex:
            raise SupersetTemplateException(
                "Infinite recursion detected in template"
            ) from ex
        except UndefinedError as ex:
            match = re.search(r'["\']([^"\']+)["\']\s+is undefined', str(ex))
            undefined_name = match.group(1) if match else None
            if undefined_name and re.search(
                r"\{\{\s*(?:[\w\.]*\.)?" + re.escape(undefined_name) + r"\s*\(", sql
            ):
                raise UndefinedTemplateFunctionException(str(ex)) from ex
            raise
        except (ArithmeticError, LookupError, TypeError, ValueError) as ex:
            # Evaluating the template's own expressions can fail on the shape
            # of the values they are given, and such a failure is the
            # template's, not the server's. ``{{ ('abc'|int(default=none)) + 1
            # }}`` is the documented way to coerce a filter value, and the
            # ``None`` arrives whenever that filter is absent. It is raised as
            # the same exception a failing macro raises, with the message
            # format the compile step above uses, because a raw Python
            # exception out of here is one no caller expects and every caller
            # passes on as a 500.
            #
            # Only these families are translated, because only they mean "an
            # expression was given the wrong kind of value" (``LookupError``
            # covers a missing key or index, as in ``{{ "{a}".format() }}``).
            # A macro's own typed failure, jinja's own errors and the worker's
            # time limit are none of them, so they keep their meaning and
            # their status.
            error_msg = str(ex)
            exception_type = type(ex).__name__

            message = f"Jinja2 template error ({exception_type}): {error_msg}"

            logger.warning(
                "Jinja2 template client error",
                extra={
                    "error_message": error_msg,
                    "template_snippet": sql[:200] if sql else None,
                    "template_length": len(sql) if sql else 0,
                    "error_type": "CLIENT_TEMPLATE_ERROR",
                    "exception_type": exception_type,
                },
                # ``LookupError`` can also come from a macro's or a driver's
                # own lookups (a server bug, not the template's), so keep the
                # traceback to tell the two apart.
                exc_info=isinstance(ex, LookupError),
            )

            raise SupersetTemplateException(message) from ex

    def render_for_discovery(
        self, sql: str, overrides: Mapping[str, Any] | None = None
    ) -> str:
        """Render as ``process_template`` would, without running any macro.

        Template parameters and other plain values are real, as are the
        request-only filter readers (``filter_values``, ``get_filters``,
        ``url_param``). Every other context callable, such as warehouse
        partition macros, ``dataset``, ``metric`` or the ``current_user_*``
        functions, and non-deterministic built-ins (``random``, ``lipsum``)
        are stubbed: using one raises ``OpaqueTemplateError`` rather than
        running it. So is a custom filter's result that is not plain data, such
        as ``to_datetime``'s, whose methods read the clock. Output is therefore
        either execution's exact SQL or an error, never a guess. Unknown
        filters, tests, extensions and processors that override
        ``process_template`` are opaque for the same reason.

        ``overrides`` are trusted context values (for example placeholder
        macros) that replace the stubbed ones as given.
        """
        if type(self).process_template is not BaseTemplateProcessor.process_template:
            raise OpaqueTemplateError()
        if self.env.extensions or self.env.finalize is not None:
            raise OpaqueTemplateError()
        env = self.env.overlay()
        env.globals = {
            name: value
            if _DISCOVERY_GLOBALS.get(name) is value
            else _discovery_value(value)
            for name, value in self.env.globals.items()
        }
        env.filters = {
            name: _reject_opaque_arguments(value)
            if _DISCOVERY_FILTERS.get(name) is value
            else _reject_opaque_arguments(_plain_result(value))
            if (name == "where_in" and isinstance(value, WhereInMacro))
            or (name == "to_datetime" and value is to_datetime)
            else _raise_opaque
            for name, value in self.env.filters.items()
        }
        # Tests such as ``is mapping`` inspect a value without using it.
        env.tests = {
            name: _reject_opaque_arguments(value)
            if DEFAULT_TESTS.get(name) is value
            else _raise_opaque
            for name, value in self.env.tests.items()
        }
        context = {
            key: _discovery_value(value)
            for key, value in self.get_template_context().items()
        }
        context.update(overrides or {})
        return env.from_string(sql).render(context)


class JinjaTemplateProcessor(BaseTemplateProcessor):
    # Macros registered below in ``set_context`` whose value is derived from the
    # live request (URL/POST args, dashboard/query-context filters, or the
    # embedded guest token), so a caller can steer what they expand to. Kept
    # here, next to the registration, so a newly added request-controllable
    # macro is classified in the same place it is wired up. Consumers that need
    # to distinguish caller-steerable expansion from identity/author-baked
    # macros (e.g. authorizing tables a request value resolves in a virtual
    # dataset) read this set. Everything not listed (the ``current_user*``
    # identity macros, ``cache_key_wrapper``, ``dataset``/``metric``, engine
    # namespaces, and ``JINJA_CONTEXT_ADDONS``) is not caller-steerable.
    REQUEST_CONTROLLABLE_MACROS = frozenset(
        {
            "url_param",
            "filter_values",
            "get_filters",
            "get_time_filter",
            "get_guest_user_attribute",
        }
    )

    def set_context(self, /, **kwargs: Any) -> None:
        super().set_context(**kwargs)
        extra_cache = ExtraCache(
            extra_cache_keys=self._extra_cache_keys,
            applied_filters=self._applied_filters,
            removed_filters=self._removed_filters,
            database=self._database,
            dialect=self._database.get_dialect(),
            table=self._table,
            query_context_filters=self._context.get("filter") or [],
        )

        self._context.update(
            {
                "url_param": partial(safe_proxy, extra_cache.url_param),
                "current_user_id": partial(safe_proxy, extra_cache.current_user_id),
                "current_username": partial(safe_proxy, extra_cache.current_username),
                "current_user_email": partial(
                    safe_proxy, extra_cache.current_user_email
                ),
                "current_user_roles": partial(
                    safe_proxy, extra_cache.current_user_roles
                ),
                "current_user_rls_rules": partial(
                    safe_proxy, extra_cache.current_user_rls_rules
                ),
                "cache_key_wrapper": partial(safe_proxy, extra_cache.cache_key_wrapper),
                "filter_values": partial(safe_proxy, extra_cache.filter_values),
                "get_filters": partial(safe_proxy, extra_cache.get_filters),
                "dataset": partial(safe_proxy, dataset_macro),
                "get_time_filter": partial(safe_proxy, extra_cache.get_time_filter),
                "get_guest_user_attribute": partial(
                    safe_proxy, extra_cache.get_guest_user_attribute
                ),
            }
        )

        def i18n_with_cache_key(default_text: str) -> str:
            # The rendered value varies by locale, so it has to vary the query
            # cache key too -- otherwise one viewer's translated SQL result is
            # served to a viewer in another locale within the cache timeout.
            # Keyed on the resolved text rather than the locale so locales that
            # resolve alike still share a cache entry.
            return extra_cache.cache_key_wrapper(i18n_macro(default_text))

        # Yields to JINJA_CONTEXT_ADDONS only. The macro is new, so an addon
        # bound to this name predates it and has to keep working across the
        # upgrade. Testing the whole context instead would also let a dataset
        # template_param called ``i18n`` -- merged into the same dict before
        # this runs -- unbind the macro and leave a non-callable in its place.
        if "i18n" not in context_addons():
            self._context["i18n"] = partial(safe_proxy, i18n_with_cache_key)

        # The `metric` filter needs the env and full context to expand other
        # filters. Bind them through a closure rather than positional args so the
        # template environment is not reachable via the macro's public
        # ``partial.args`` from inside a template.
        def metric_with_context(metric_key: str, dataset_id: int | None = None) -> str:
            return metric_macro(self.env, self._context, metric_key, dataset_id)

        self._context["metric"] = partial(safe_proxy, metric_with_context)

        # The `get_dataset_id` macro needs the current database context to look up
        # the dataset. Bind it through a closure so the template environment
        # only needs to provide the dataset name and optional location qualifiers.
        def get_dataset_id_with_context(
            dataset_name: str,
            schema: str | type[_Unset] | None = _Unset,
            catalog: str | type[_Unset] | None = _Unset,
        ) -> int:
            return get_dataset_id_macro(
                database=self._database,
                dataset_name=dataset_name,
                schema=schema,
                catalog=catalog,
            )

        self._context["get_dataset_id"] = partial(
            safe_proxy, get_dataset_id_with_context
        )


class NoOpTemplateProcessor(BaseTemplateProcessor):
    def process_template(self, sql: str, /, **kwargs: Any) -> str:
        """
        Makes processing a template a noop
        """
        return str(sql)

    def render_for_discovery(
        self, sql: str, overrides: Mapping[str, Any] | None = None
    ) -> str:
        """Templates are not processed, so discovery sees the SQL unchanged."""
        if type(self).process_template is not NoOpTemplateProcessor.process_template:
            raise OpaqueTemplateError()
        return str(sql)


class PrestoTemplateProcessor(JinjaTemplateProcessor):
    """Presto Jinja context

    The methods described here are namespaced under ``presto`` in the
    jinja context as in ``SELECT '{{ presto.some_macro_call() }}'``
    """

    engine = "presto"

    def set_context(self, /, **kwargs: Any) -> None:
        super().set_context(**kwargs)
        self._context[self.engine] = {
            "first_latest_partition": partial(safe_proxy, self.first_latest_partition),
            "latest_partitions": partial(safe_proxy, self.latest_partitions),
            "latest_sub_partition": partial(safe_proxy, self.latest_sub_partition),
            "latest_partition": partial(safe_proxy, self.latest_partition),
        }

    def _partition_table(self, table_name: str) -> Table:
        """
        The table a partition macro reads, after checking it may read it.

        The name is read once, the way ``process_jinja_sql`` reads a constant
        macro argument, and that same table is both checked and read. Parts
        the name leaves out resolve to the processor's catalog and schema.

        :raises SupersetParseError: If the name has more than three parts or an
            empty part, or names a table outside the allowed set
        :raises ValueError: If the name has a catalog part
        """
        table = partition_macro_table(table_name, self.engine)
        if table.catalog is not None:
            raise ValueError(
                "Partition macros take a table name as `schema.table` or `table`"
            )
        self._check_partition_table(table, table_name)
        return table.qualify(catalog=self._catalog, schema=self._schema)

    def _check_partition_table(self, table: Table, table_name: str) -> None:
        """
        Refuse a partition macro call on a table outside the allowed set.

        ``table`` is the table as named in the macro call, so a call
        ``process_jinja_sql`` found in the template matches, and any other
        call (one it could not see, such as a subscript or an alias) does not.
        A user with access to the whole database may read any table.

        :param table: The table as named in the macro call, before qualifying
        :param table_name: The name passed to the macro, for the error message
        """
        allowed = getattr(self, "_allowed_partition_tables", None)
        if allowed is None:
            return
        if table not in allowed and not (
            security_manager.can_access_database(self._database)
        ):
            raise SupersetParseError(
                str(table_name),
                self._database.db_engine_spec.engine,
                message=(
                    "Unable to determine the table referenced by a partition "
                    "macro; use a single constant table reference"
                ),
            )

    def first_latest_partition(self, table_name: str) -> str | None:
        """
        Gets the first value in the array of all latest partitions

        :param table_name: table name in the format `schema.table`
        :return: the first (or only) value in the latest partition array
        :raises IndexError: If no partition exists
        """

        latest_partitions = self.latest_partitions(table_name)
        return latest_partitions[0] if latest_partitions else None

    def latest_partitions(self, table_name: str) -> list[str] | None:
        """
        Gets the array of all latest partitions

        :param table_name: table name in the format `schema.table`
        :return: the latest partition array
        """

        # pylint: disable=import-outside-toplevel
        from superset.db_engine_specs.presto import PrestoEngineSpec

        return cast(PrestoEngineSpec, self._database.db_engine_spec).latest_partition(
            database=self._database, table=self._partition_table(table_name)
        )[1]

    def latest_sub_partition(self, table_name: str, **kwargs: Any) -> Any:
        # pylint: disable=import-outside-toplevel
        from superset.db_engine_specs.presto import PrestoEngineSpec

        return cast(
            PrestoEngineSpec, self._database.db_engine_spec
        ).latest_sub_partition(
            database=self._database,
            table=self._partition_table(table_name),
            **kwargs,
        )

    latest_partition = first_latest_partition


class HiveTemplateProcessor(PrestoTemplateProcessor):
    engine = "hive"


class SparkTemplateProcessor(HiveTemplateProcessor):
    engine = "spark"

    def get_template_context(self, /, **kwargs: Any) -> dict[str, Any]:
        context = super().get_template_context(**kwargs)
        # Backwards compatibility if migrating from Hive.
        context["hive"] = context["spark"]
        return context


class TrinoTemplateProcessor(PrestoTemplateProcessor):
    engine = "trino"

    def get_template_context(self, /, **kwargs: Any) -> dict[str, Any]:
        context = super().get_template_context(**kwargs)
        # Backwards compatibility if migrating from Presto.
        context["presto"] = context["trino"]
        return context


DEFAULT_PROCESSORS = {
    "presto": PrestoTemplateProcessor,
    "hive": HiveTemplateProcessor,
    "spark": SparkTemplateProcessor,
    "trino": TrinoTemplateProcessor,
}


@lru_cache(maxsize=LRU_CACHE_MAX_SIZE)
def get_template_processors() -> dict[str, Any]:
    processors = current_app.config.get("CUSTOM_TEMPLATE_PROCESSORS", {})
    for engine, processor in DEFAULT_PROCESSORS.items():
        # do not overwrite engine-specific CUSTOM_TEMPLATE_PROCESSORS
        if engine not in processors:
            processors[engine] = processor

    return processors


def get_template_processor(
    database: "Database",
    table: "SqlaTable" | None = None,
    query: "Query" | None = None,
    /,
    **kwargs: Any,
) -> BaseTemplateProcessor:
    """
    Build the template processor for a database.

    ``database``, ``table`` and ``query`` are positional-only, so a keyword
    argument with one of those names is a template variable (a dataset's
    template params can be named ``database`` or ``table``, for example). The
    exceptions are the names in ``RESERVED_TEMPLATE_PARAM_NAMES``, which the
    processor takes as its own keyword arguments. A template variable named
    after a built-in macro (such as ``url_param`` or ``filter_values``), a
    ``JINJA_CONTEXT_ADDONS`` entry, or the engine's namespace on Presto, Hive,
    Spark and Trino (Spark also sets ``hive``, Trino also sets ``presto``) is
    hidden by that macro. The processor class is called as
    ``template_processor(database, query, table, **kwargs)``; note that
    ``query`` comes before ``table`` there, unlike in this function.
    """
    if feature_flag_manager.is_feature_enabled("ENABLE_TEMPLATE_PROCESSING"):
        template_processor = get_template_processors().get(
            database.backend, JinjaTemplateProcessor
        )
    else:
        template_processor = NoOpTemplateProcessor
    return template_processor(database, query, table, **kwargs)


def i18n_macro(default_text: str) -> str:
    """Jinja macro for translating asset metadata into the viewer's locale.

    Usage in SQL-templated content (e.g. virtual dataset SQL or a metric expression)::

        {{ i18n('Sales') }}

    Resolution is delegated to the configured ``TRANSLATION_HOOK`` and gated by
    the ``ENABLE_I18N_ASSET_TRANSLATIONS`` feature flag; when the feature is off
    or no translation exists, the original text is returned unchanged. See
    ``superset.utils.i18n`` and SIP-161.
    """
    # pylint: disable=import-outside-toplevel
    from superset.utils.i18n import translate

    # ``or default_text`` rather than ``or ""``: translate() already promises to
    # return the original text on every fallback path, and mirroring that promise
    # here means a future change to it cannot blank out a label.
    return (
        translate(default_text, model_name="template", field_name="i18n")
        or default_text
    )


def dataset_macro(
    dataset_id: int,
    include_metrics: bool = False,
    columns: list[str] | None = None,
    alias: str | None = None,
) -> str:
    """
    Given a dataset ID, return the SQL that represents it.

    The generated SQL includes all columns (including computed) by default. Optionally
    the user can also request metrics to be included, and columns to group by.

    The ``alias`` parameter allows the user to specify an explicit alias for the
    returned subquery.
    """
    # pylint: disable=import-outside-toplevel
    from superset.daos.dataset import DatasetDAO

    dataset = DatasetDAO.find_by_id(dataset_id)
    if not dataset:
        raise DatasetNotFoundError(f"Dataset {dataset_id} not found!")

    columns = columns or [column.column_name for column in dataset.columns]
    metrics = [metric.metric_name for metric in dataset.metrics]
    query_obj: QueryObjectDict = {
        "is_timeseries": False,
        "filter": [],
        "metrics": metrics if include_metrics else None,
        "columns": cast(list[Column], columns),
        "from_dttm": None,
        "to_dttm": None,
    }
    sqla_query = dataset.get_query_str_extended(query_obj, mutate=False)
    sql = sqla_query.sql

    if alias:
        safe_alias = dataset.database.quote_identifier(alias)
    else:
        safe_alias = f"dataset_{dataset.id}"

    return f"(\n{sql}\n){_subquery_alias_suffix(dataset.database, safe_alias)}"


def _subquery_alias_suffix(database: Database | None, alias: str) -> str:
    """
    Render the alias that follows a subquery the way the database's SQLAlchemy
    dialect does for its own subqueries: `` AS alias`` on most engines, but
    `` alias`` on dialects that reject ``AS`` before a table alias (Oracle).
    """
    if database is None:
        return f" AS {alias}"
    dialect = database.get_dialect()
    compiler = dialect.statement_compiler(dialect, None)
    return compiler.get_render_as_alias_suffix(alias)


def get_dataset_id_from_context(metric_key: str) -> int:
    """
    Retrieves the Dataset ID from the request context.

    :param metric_key: the metric key.
    :returns: the dataset ID.
    """
    # pylint: disable=import-outside-toplevel
    from superset.daos.chart import ChartDAO
    from superset.views.utils import get_request_json_body, loads_request_json

    form_data: dict[str, Any] = {}
    exc_message = _(
        "Please specify the Dataset ID for the ``%(name)s`` metric in the Jinja macro.",
        name=metric_key,
    )

    if has_request_context():
        if payload := get_request_json_body():
            if dataset_id := payload.get("datasource", {}).get("id"):
                return dataset_id
            form_data.update(payload.get("form_data", {}))
        request_form = loads_request_json(request.form.get("form_data"))
        form_data.update(request_form)
        request_args = loads_request_json(request.args.get("form_data"))
        form_data.update(request_args)

    if form_data := (form_data or getattr(g, "form_data", {})):
        if datasource_info := form_data.get("datasource"):
            if isinstance(datasource_info, dict):
                return datasource_info["id"]
            return datasource_info.split("__")[0]
        url_params = form_data.get("queries", [{}])[0].get("url_params", {})
        if dataset_id := url_params.get("datasource_id"):
            return dataset_id
        if chart_id := (form_data.get("slice_id") or url_params.get("slice_id")):
            chart_data = ChartDAO.find_by_id(chart_id)
            if not chart_data:
                raise SupersetTemplateException(exc_message)
            return chart_data.datasource_id

    raise SupersetTemplateException(exc_message)


def guest_user_can_access_dataset(dataset: SqlaTable) -> bool:
    """
    Whether the current guest (embedded) user may read the given dataset.

    Guest access is granted per dashboard, so the dataset must back at least
    one chart on a dashboard the guest token covers; a ``datasets`` allowlist
    on the token further restricts the reachable IDs.

    :param dataset: a dataset resolved without the DAO base filter.
    :returns: whether the guest user may read the dataset.
    """
    guest_user = security_manager.get_current_guest_user_if_guest()
    if not guest_user:
        return False

    allowed_datasets: list[int] | None = guest_user.guest_token.get("datasets")
    if allowed_datasets is not None and (
        not isinstance(allowed_datasets, list) or dataset.id not in allowed_datasets
    ):
        return False

    return any(
        security_manager.has_guest_access(dashboard)
        for slc in dataset.slices
        for dashboard in slc.dashboards
    )


def metric_macro(
    env: Environment,
    context: dict[str, Any],
    metric_key: str,
    dataset_id: int | None = None,
) -> str:
    """
    Given a metric key, returns its syntax.

    The ``dataset_id`` is optional and if not specified, will be retrieved
    from the request context (if available).

    :param metric_key: the metric key.
    :param dataset_id: the ID for the dataset the metric is associated with.
    :returns: the macro SQL syntax.
    """
    # pylint: disable=import-outside-toplevel
    from superset.daos.dataset import DatasetDAO

    if not dataset_id:
        dataset_id = get_dataset_id_from_context(metric_key)

    # Embedded (guest) user access is validated at the dashboard level, so the
    # regular DAO filter is bypassed for them and dashboard-level scope is
    # enforced explicitly below.
    dataset = DatasetDAO.find_by_id(
        dataset_id,
        skip_base_filter=security_manager.is_guest_user(),
    )
    if not dataset:
        raise DatasetNotFoundError(f"Dataset ID {dataset_id} not found.")

    # With the base filter skipped, scope a guest to datasets reachable through
    # a dashboard their token grants; reuse the not-found error for consistency.
    if security_manager.is_guest_user() and not guest_user_can_access_dataset(dataset):
        raise DatasetNotFoundError(f"Dataset ID {dataset_id} not found.")

    metrics: dict[str, str] = {
        metric.metric_name: metric.expression for metric in dataset.metrics
    }
    if metric_key not in metrics:
        raise SupersetTemplateException(
            _(
                "Metric ``%(metric_name)s`` not found in %(dataset_name)s.",
                metric_name=metric_key,
                dataset_name=dataset.table_name,
            )
        )

    definition = metrics[metric_key]
    template = env.from_string(definition)
    definition = template.render(context)

    return definition


def get_dataset_id_macro(
    database: Database,
    dataset_name: str,
    schema: str | type[_Unset] | None = _Unset,
    catalog: str | type[_Unset] | None = _Unset,
) -> int:
    """
    Given a dataset name and context criteria, return its internal ID.

    The dataset is looked up based on its name, the current database, and optional
    qualifiers like schema and catalog. If multiple datasets match or if no dataset
    is found, an explicit error is raised to help disambiguate the context.
    """
    # pylint: disable=import-outside-toplevel
    from sqlalchemy.orm.exc import MultipleResultsFound

    from superset.daos.dataset import DatasetDAO

    criteria = {
        key: value
        for key, value in {
            "database_id": database.id,
            "catalog": catalog,
            "schema": schema,
        }.items()
        if value is not _Unset
    }

    def dump_criteria() -> str:
        return ", ".join(f"{key}={value!r}" for key, value in criteria.items())

    try:
        dataset = DatasetDAO.get_table_by_catalog_schema_and_name(
            table_name=dataset_name,
            **criteria,
        )
    except MultipleResultsFound as ex:
        raise DatasetInvalidError(
            f"Multiple datasets named '{dataset_name}' match the"
            f" criteria ({dump_criteria()}). Please add more qualifiers"
            " (schema or catalog) to disambiguate."
        ) from ex

    if dataset is None:
        raise DatasetNotFoundError(
            f"No dataset named '{dataset_name}' matches the criteria"
            f" ({dump_criteria()})."
        )

    return dataset.id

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

from typing import Any, TYPE_CHECKING

import pyarrow as pa
from flask import current_app as app
from flask_babel import gettext as __
from jinja2.exceptions import TemplateError

from superset import db, is_feature_enabled
from superset.common.db_query_status import QueryStatus
from superset.constants import (
    QUERY_EXECUTED_SCRIPT_KEY,
    QUERY_EXECUTED_SCRIPT_MUTATE_AFTER_SPLIT_KEY,
)
from superset.daos.database import DatabaseDAO
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetErrorException, SupersetParseError
from superset.models.sql_lab import Query, TabState
from superset.sql.parse import process_jinja_sql, SQLScript, Table
from superset.utils import json

if TYPE_CHECKING:
    from superset.models.core import Database

DATABASE_KEYS = [
    "allow_file_upload",
    "allow_ctas",
    "allow_cvas",
    "allow_dml",
    "allow_run_async",
    "allows_cost_estimate",
    "allows_subquery",
    "backend",
    "database_name",
    "expose_in_sqllab",
    "force_ctas_schema",
    "id",
    "disable_data_preview",
    "disable_drill_to_detail",
    "allow_multi_catalog",
    "engine_information",
]


def apply_display_max_row_configuration_if_require(  # pylint: disable=invalid-name
    sql_results: dict[str, Any], max_rows_in_result: int
) -> dict[str, Any]:
    """
    Given a `sql_results` nested structure, applies a limit to the number of rows

    `sql_results` here is the nested structure coming out of sql_lab.get_sql_results, it
    contains metadata about the query, as well as the data set returned by the query.
    This method limits the number of rows adds a `displayLimitReached: True` flag to the
    metadata.

    :param max_rows_in_result:
    :param sql_results: The results of a sql query from sql_lab.get_sql_results
    :returns: The mutated sql_results structure
    """

    def is_require_to_apply() -> bool:
        return (
            sql_results["status"] == QueryStatus.SUCCESS
            and sql_results["query"]["rows"] > max_rows_in_result
        )

    if is_require_to_apply():
        sql_results["data"] = sql_results["data"][:max_rows_in_result]
        sql_results["displayLimitReached"] = True
    return sql_results


def write_ipc_buffer(table: pa.Table) -> pa.Buffer:
    sink = pa.BufferOutputStream()

    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)

    return sink.getvalue()


def _tab_position(extra_json: str | None) -> int | None:
    try:
        position = json.loads(extra_json or "{}").get("position")
    except (AttributeError, TypeError, ValueError):
        return None
    if isinstance(position, bool) or not isinstance(position, int):
        return None
    return position


def _order_tab_states(rows: list[Any]) -> list[dict[str, Any]]:
    """
    Order tab states by the ``position`` saved in their ``extra_json`` when
    tabs are dragged; tabs without one keep their id order, after the others.
    ``rows`` must already be in id order (the sort is stable).
    """
    positions = [_tab_position(extra_json) for _id, _label, extra_json in rows]
    ordered = sorted(
        zip(rows, positions, strict=True),
        key=lambda item: (item[1] is None, item[1] or 0),
    )
    return [{"id": row[0], "label": row[1]} for row, _position in ordered]


def bootstrap_sqllab_data(user_id: int | None) -> dict[str, Any]:
    tabs_state: list[Any] = []
    active_tab: Any = None
    databases: dict[int, Any] = {}
    for database in DatabaseDAO.find_all():
        json_data = database.to_json()
        databases[database.id] = {
            k: json_data[k] if k in json_data else getattr(database, k, None)
            for k in DATABASE_KEYS
        }
        databases[database.id]["allows_virtual_table_explore"] = (
            database.allows_virtual_table_explore
        )

    # These are unnecessary if sqllab backend persistence is disabled
    if is_feature_enabled("SQLLAB_BACKEND_PERSISTENCE"):
        # send list of tab state ids, in the order the user arranged them
        tabs_state = _order_tab_states(
            db.session.query(TabState.id, TabState.label, TabState.extra_json)
            .filter_by(user_id=user_id)
            .order_by(TabState.id)
            .all()
        )
        # return first active tab, or fallback to another one if no tab is active
        active_tab = (
            db.session.query(TabState)
            .filter_by(user_id=user_id)
            .order_by(TabState.active.desc())
            .first()
        )

    return {
        "tab_state_ids": tabs_state,
        "active_tab": active_tab.to_dict() if active_tab else None,
        "databases": databases,
    }


def is_export_sql_read_only(sql: str, engine: str) -> bool:
    """Reject detected writes and opaque scripting bodies unsafe to rerun."""
    try:
        script = SQLScript(sql, engine)
        # Opaque control flow can hide writes on any SQL engine. BigQuery
        # parsing can also omit branches and trailing statements, so keep its
        # stricter policy for every unparseable statement. Metadata and KQL
        # reads on other engines do not become unsafe just for lacking an AST.
        return not (
            (engine == "bigquery" and script.has_unparseable_statement)
            or script.has_opaque_scripting_body()
            or script.has_mutation()
        )
    except SupersetParseError:
        # Unsupported BigQuery scripting syntax may hide writes. Other engines
        # retain their export fallback rather than treating a parse failure as
        # proof of mutation (e.g. dialect-specific metadata commands).
        return engine != "bigquery"


def validate_export_sql(sql: str, engine: str) -> None:
    """Reject export re-execution of scripts that can repeat writes."""
    if not is_export_sql_read_only(sql, engine):
        raise SupersetErrorException(
            SupersetError(
                message=__(
                    "Export cannot re-execute scripts that modify data or schema, "
                    "opaque control-flow blocks on any engine, or BigQuery statements "
                    "that cannot be fully parsed. Export stored results instead; "
                    "if unavailable, run a standalone read-only query to export "
                    "the data."
                ),
                error_type=SupersetErrorType.RESULTS_BACKEND_ERROR,
                level=ErrorLevel.ERROR,
            ),
            status=400,
        )


def get_export_sql(query: Query, *, check_mode: bool = True) -> str:
    """Return the SQL an export reruns, preferring a stored read-only script.

    A stored script is refused when it was stored for the other
    ``MUTATE_AFTER_SPLIT`` mode, because replaying it would apply the mutator
    twice or not at all. Pass ``check_mode=False`` to only pick the SQL, for
    callers that do not replay it themselves.
    """
    if query.select_sql:
        return query.select_sql
    script = query.extra.get(QUERY_EXECUTED_SCRIPT_KEY)
    if isinstance(script, str) and is_export_sql_read_only(
        script, query.database.db_engine_spec.engine
    ):
        stored_mode = query.extra.get(QUERY_EXECUTED_SCRIPT_MUTATE_AFTER_SPLIT_KEY)
        if (
            check_mode
            and isinstance(stored_mode, bool)
            and stored_mode != bool(app.config["MUTATE_AFTER_SPLIT"])
        ):
            raise SupersetErrorException(
                SupersetError(
                    message=__(
                        "The MUTATE_AFTER_SPLIT setting changed after this query "
                        "ran, so its export cannot be replayed faithfully. Run the "
                        "query again, then export."
                    ),
                    error_type=SupersetErrorType.RESULTS_BACKEND_ERROR,
                    level=ErrorLevel.ERROR,
                ),
                status=400,
            )
        return script
    return query.executed_sql


def scan_partition_macros(sql: str, database: Database) -> tuple[set[Table], bool]:
    """
    Scan ``sql`` for partition macros without rendering.

    Returns ``(tables, unresolvable)`` from a single template parse so the
    allowed table set and the pre-render access check stay in step:

    - ``tables`` holds the tables statically named in partition macros, which
      are the only tables partition macros may read while ``sql`` renders
      (see ``BaseTemplateProcessor.set_allowed_partition_tables``).
    - ``unresolvable`` is True when the template could not be parsed (a
      syntax error, or nesting too deep for the parser) or a partition macro's
      table could not be determined statically, so callers
      still run the pre-render access check to decide how to treat it.

    With templating off nothing renders, so this returns ``(set(), False)``.
    """
    try:
        return (
            process_jinja_sql(sql, database, partition_macros_only=True).tables,
            False,
        )
    except (SupersetParseError, TemplateError, RecursionError):
        # ``RecursionError``: a template nested too deeply for the parser. As
        # with a template that does not parse, its tables are unknown, so the
        # callers' access check still runs.
        return set(), True


def render_and_authorize_sql(
    database: Database,
    sql: str,
    template_params: dict[str, Any],
    catalog: str | None,
    schema: str | None,
) -> str:
    """
    Render templated SQL once and check access on the rendered text.

    The returned text is exactly the text the access check parsed. Callers run
    it (or estimate it, or inspect it) as-is, without rendering it again, so
    the checked text and the executed text are the same string even when a
    template renders differently from one call to the next.

    Partition macros (e.g. ``latest_partition``) query the table they name
    while the template renders, so those tables are checked first, before
    rendering, and the render refuses a partition macro call on any table that
    check did not cover.

    :param database: The database the SQL runs against
    :param sql: The SQL, possibly templated
    :param template_params: Parameters to render the template with
    :param catalog: Catalog the query runs in, if any
    :param schema: Schema the query runs in, if any
    :returns: The rendered SQL
    :raises SupersetSecurityException: If the user cannot access the SQL
    :raises jinja2.exceptions.TemplateError: If the template could not be rendered
    :raises SupersetParseError: If the SQL could not be parsed for the check
    :raises SupersetTemplateException: If the template could not be rendered
    """
    # pylint: disable=import-outside-toplevel
    from superset import security_manager
    from superset.jinja_context import get_template_processor

    access_kwargs: dict[str, Any] = {
        "database": database,
        "sql": sql,
        "catalog": catalog,
        "schema": schema,
        "template_params": template_params,
        "force_dataset_match": True,
    }
    allowed_partition_tables, unresolvable = scan_partition_macros(sql, database)
    if allowed_partition_tables or unresolvable:
        security_manager.raise_for_access(**access_kwargs, rendered_sql="")

    # Unqualified tables in partition macros resolve where the access check
    # resolved them, and partition macros only read the tables it covered.
    processor = get_template_processor(database)
    processor.set_default_location(catalog, schema)
    processor.set_allowed_partition_tables(allowed_partition_tables)
    rendered_sql = processor.process_template(sql, **template_params)
    security_manager.raise_for_access(**access_kwargs, rendered_sql=rendered_sql)
    return rendered_sql

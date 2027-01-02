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

import logging
from collections.abc import Iterable
from typing import Any, Optional, TYPE_CHECKING

import pandas as pd
from flask import current_app as app

from superset import is_feature_enabled
from superset.charts.data.form_data import set_query_context_form_data
from superset.commands.dataset.exceptions import DatasetSamplesFailedError
from superset.common.chart_data import ChartDataResultType
from superset.common.query_context_factory import QueryContextFactory
from superset.common.utils.query_cache_manager import QueryCacheManager
from superset.constants import CacheRegion, MCP_DASHBOARD_TIME_FILTER_SUBJECT
from superset.daos.datasource import DatasourceDAO
from superset.utils.core import (
    apply_max_row_limit,
    extract_dataframe_dtypes,
    extract_display_labels,
    QueryStatus,
)

if TYPE_CHECKING:
    from superset.common.query_context import QueryContext
    from superset.daos.datasource import Datasource

logger = logging.getLogger(__name__)


def get_limit_clause(page: Optional[int], per_page: Optional[int]) -> dict[str, int]:
    samples_row_limit = app.config.get("SAMPLES_ROW_LIMIT", 1000)
    limit = samples_row_limit
    offset = 0

    if isinstance(page, int) and isinstance(per_page, int):
        limit = int(per_page)
        if limit < 0:
            # reset limit value if input is invalid
            limit = samples_row_limit
        elif limit:
            limit = apply_max_row_limit(limit)

        offset = max((int(page) - 1) * limit, 0)

    return {"row_offset": offset, "row_limit": limit}


def replace_verbose_with_column(
    filters: list[dict[str, Any]],
    columns: Iterable[Any],
    verbose_attr: str = "verbose_name",
    column_attr: str = "column_name",
) -> None:
    """
    Replace filter 'col' values that match column verbose_name with the column_name.
    Operates in-place on the filters list

    Args:
        filters: List of filter dicts, each must have 'col' key.
        columns: Iterable of column objects with verbose_name and column_name.
        verbose_attr: Attribute name for verbose/label.
        column_attr: Attribute name for actual column name.
    """
    for f in filters:
        col_value = f.get("col")
        if col_value is None:
            logger.warning("Filter missing 'col' key: %s", f)
            continue

        match = None
        for col in columns:
            if not hasattr(col, verbose_attr) or not hasattr(col, column_attr):
                logger.warning(
                    "Column object %s missing expected attributes '%s' or '%s'",
                    col,
                    verbose_attr,
                    column_attr,
                )
                continue

            if getattr(col, verbose_attr) == col_value:
                match = getattr(col, column_attr)
                break

        if match:
            f["col"] = match


def skips_count_star(datasource: Datasource) -> bool:
    """
    Whether Samples should skip its ``COUNT(*)`` for this datasource.

    A dataset with a declared partition column is a partitioned warehouse table
    (Impala/Hive in practice), often tens of billions of rows. The samples rows
    query is bounded by its row limit, but the count is not: unless the request
    happens to filter the mapped column, it is an unfiltered full-table scan,
    which on those tables runs until it times out. For these datasets the total
    is reported as a lower bound instead, derived from one extra probe row on
    the bounded rows query, so Samples never issues a query that is both
    unfiltered by partition and unbounded.

    Gated on the feature flag like the rest of partition filter mapping, so a
    deployment that never turned it on keeps the exact count.
    """
    return is_feature_enabled("PARTITION_FILTER_MAPPING") and bool(
        getattr(datasource, "partition_column", None)
    )


def _name_limit_dashboard(
    dashboard_id: int | None, *query_contexts: QueryContext | None
) -> None:
    """Name the dashboard whose time range limits apply to the queries."""
    if not dashboard_id:
        return
    for query_context in query_contexts:
        if query_context is not None:
            query_context.limit_dashboard_id = dashboard_id


def _split_samples_form_data(
    payload: dict[str, Any] | None, dashboard_id: int | None
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """
    Separate the payload keys that describe the request from the query object.

    ``viz_type``, ``x_axis``, ``x_axis_time_filter_declined``,
    ``extra_form_data``, an MCP-generated chart's time filter subject and
    ``url_params`` belong on the form data: the first drives result handling,
    the next four scope a time range to the chart's time columns as the chart
    does, the last is what the ``url_param()`` Jinja macro reads.
    """
    form_data: dict[str, Any] = {"dashboardId": dashboard_id} if dashboard_id else {}
    if payload:
        payload = dict(payload)
        if "viz_type" in payload:
            form_data["viz_type"] = payload.pop("viz_type")
        for key in ("x_axis", "x_axis_time_filter_declined", "extra_form_data"):
            if (value := payload.pop(key, None)) is not None:
                form_data[key] = value
        # Loaded under the schema's attribute name; the form data key is the
        # one MCP-generated charts save.
        if subject := payload.pop("mcp_dashboard_time_filter_subject", None):
            form_data[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = subject
        if url_params := payload.pop("url_params", None):
            form_data["url_params"] = url_params
    return payload, form_data or None


def get_samples(  # pylint: disable=too-many-arguments
    datasource_type: str,
    datasource_id: int,
    force: bool = False,
    page: int = 1,
    per_page: int = 1000,
    payload: dict[str, Any] | None = None,
    datasource: Datasource | None = None,
    dashboard_id: int | None = None,
    limit_dashboard_id: int | None = None,
) -> dict[str, Any]:
    if datasource is None:
        datasource = DatasourceDAO.get_datasource(
            datasource_type=datasource_type,
            database_id_or_uuid=str(datasource_id),
        )

    payload, form_data = _split_samples_form_data(payload, dashboard_id)
    limit_clause = get_limit_clause(page, per_page)
    skip_count = skips_count_star(datasource)
    # Without a count, one row past the page is what tells "there is another
    # page" apart from "this was the last one".
    query_limit_clause = (
        {
            **limit_clause,
            "row_limit": (limit_clause["row_limit"] or app.config["SAMPLES_ROW_LIMIT"])
            + 1,
        }
        if skip_count
        else limit_clause
    )

    # todo(yongjie): Constructing count(*) and samples in the same query_context,
    if payload is None:
        # constructing samples query
        samples_instance = QueryContextFactory().create(
            datasource={
                "type": datasource.type,
                "id": datasource.id,
            },
            queries=[query_limit_clause],
            form_data=form_data,
            result_type=ChartDataResultType.SAMPLES,
            force=force,
        )
    else:
        # Use column names replacing verbose column names(Label)
        replace_verbose_with_column(payload.get("filters", []), datasource.columns)

        # constructing drill detail query
        # When query_type == 'samples' the `time filter` will be removed,
        # so it is not applicable drill detail query
        samples_instance = QueryContextFactory().create(
            datasource={
                "type": datasource.type,
                "id": datasource.id,
            },
            queries=[{**payload, **query_limit_clause}],
            form_data=form_data,
            result_type=ChartDataResultType.DRILL_DETAIL,
            force=force,
        )

    count_star_instance = (
        None
        if skip_count
        else _count_star_query_context(datasource, payload, form_data, force)
    )
    _name_limit_dashboard(limit_dashboard_id, samples_instance, count_star_instance)

    # The samples request body is not shaped like a chart data request, so Jinja
    # macros such as url_param() would otherwise see no form data and render
    # their defaults, making drill to detail query something other than the
    # chart it was opened from.
    set_query_context_form_data(samples_instance, datasource.id, datasource.type)

    try:
        # Enforce access control before fetching data.
        # This prevents users with "can samples on Datasource" permission from
        # reading samples from datasets they don't have access to.
        samples_instance.raise_for_access()
        count_star_data = _get_count_star_data(datasource, count_star_instance)

        engine_spec = datasource.database.db_engine_spec
        row_offset = limit_clause["row_offset"]
        row_limit = limit_clause["row_limit"]

        via_cursor = not engine_spec.supports_offset and row_offset > 0
        if via_cursor:
            try:
                sample_data = _fetch_samples_via_cursor(
                    datasource=datasource,
                    samples_instance=samples_instance,
                    count_star_data=count_star_data,
                    page_index=row_offset // row_limit,
                    page_size=row_limit,
                )
            except DatasetSamplesFailedError:
                raise
            except Exception as exc:
                QueryCacheManager.delete(
                    count_star_data.get("cache_key"), CacheRegion.DATA
                )
                logger.exception("Cursor-based samples pagination failed")
                raise DatasetSamplesFailedError(
                    "Failed to fetch samples via cursor pagination"
                ) from exc
        else:
            sample_data = samples_instance.get_payload()["queries"][0]
            if sample_data.get("status") == QueryStatus.FAILED:
                QueryCacheManager.delete(
                    count_star_data.get("cache_key"), CacheRegion.DATA
                )
                raise DatasetSamplesFailedError(
                    _failed_query_message(datasource, sample_data)
                )

        sample_data["page"] = page
        sample_data["per_page"] = per_page
        if skip_count:
            _set_lower_bound_total(
                sample_data, row_offset, row_limit, probed=not via_cursor
            )
        else:
            sample_data["total_count"] = count_star_data["data"][0]["COUNT(*)"]
            sample_data["total_count_is_lower_bound"] = False
        return sample_data
    except (IndexError, KeyError) as exc:
        raise DatasetSamplesFailedError from exc


def _count_star_query_context(
    datasource: Datasource,
    payload: dict[str, Any] | None,
    form_data: dict[str, Any] | None,
    force: bool,
) -> QueryContext:
    count_star_metric = {
        "metrics": [
            {
                "expressionType": "SQL",
                "sqlExpression": "COUNT(*)",
                "label": "COUNT(*)",
            }
        ]
    }
    query = {**payload, **count_star_metric} if payload else dict(count_star_metric)
    if extras := query.get("extras"):
        # ``QueryObject`` keeps the mapping it is handed, and the samples query
        # rewrites its own ``extras`` in place while it is validated (Jinja
        # rendering, comment normalization) - before this query is
        # access-checked. Its own copy keeps it reading what the request sent.
        query["extras"] = dict(extras)
    return QueryContextFactory().create(
        datasource={
            "type": datasource.type,
            "id": datasource.id,
        },
        queries=[query],
        form_data=form_data,
        result_type=ChartDataResultType.FULL,
        force=force,
        # A drill payload's count bounds the same columns as its rows.
        drill_detail=payload is not None,
    )


def _failed_query_message(datasource: Datasource, query: dict[str, Any]) -> str:
    """
    Describe a failed query the way its engine spec does.

    The query payload carries only the driver's raw error text, not the structured
    errors, so the engine spec reads that text back out of a new exception.
    """
    error = query.get("error")
    if not error:
        return ""
    errors = datasource.database.db_engine_spec.extract_errors(
        Exception(str(error)), database_name=datasource.database.unique_name
    )
    return "\n".join(item.message for item in errors) or str(error)


def _get_count_star_data(
    datasource: Datasource,
    count_star_instance: QueryContext | None,
) -> dict[str, Any]:
    """Run the count query, or return an empty payload when it was skipped."""
    if count_star_instance is None:
        return {}

    count_star_instance.raise_for_access()
    count_star_data = count_star_instance.get_payload()["queries"][0]
    if count_star_data.get("status") == QueryStatus.FAILED:
        raise DatasetSamplesFailedError(
            _failed_query_message(datasource, count_star_data)
        )
    return count_star_data


def _set_lower_bound_total(
    sample_data: dict[str, Any], row_offset: int, row_limit: int, probed: bool
) -> None:
    """
    Report the total as "the rows up to and including this page".

    The rows query asked for one probe row past the page. If it came back there
    is at least one more page, so the probe is trimmed and the total flagged as
    a lower bound; if it did not, this page is the last one and the total is
    exact. The cursor path pages with an exact page size and has no probe row
    (``probed=False``), so a full page is taken to mean there may be more.
    """
    data = sample_data.get("data") or []
    page_size = row_limit or app.config["SAMPLES_ROW_LIMIT"]
    if probed:
        has_more = len(data) > page_size
        if has_more:
            data = data[:page_size]
            sample_data["data"] = data
            sample_data["rowcount"] = len(data)
    else:
        has_more = len(data) >= page_size
    sample_data["total_count"] = row_offset + len(data)
    sample_data["total_count_is_lower_bound"] = has_more


def _fetch_samples_via_cursor(
    datasource: Datasource,
    samples_instance: QueryContext,
    count_star_data: dict[str, Any],
    page_index: int,
    page_size: int,
) -> dict[str, Any]:
    """
    Fetch a single page of samples via engine-spec cursor pagination.

    Used when ``datasource.database.db_engine_spec.supports_offset`` is
    False and a non-first page is requested. Compiles the same SQL Superset
    would run for the normal samples payload — without executing it — and
    delegates cursor iteration to the engine spec. The engine spec is
    responsible for stripping any trailing ``LIMIT`` from the SQL so the
    cursor is not capped to a single page.

    ``coltypes`` are inferred from the returned rows with
    ``extract_dataframe_dtypes``, the same function the non-cursor path
    uses to type page 1 — it works off the actual returned values, not
    ``cursor.description``, so no ES-type-to-coltype translator is needed
    and no extra query is required to source them.
    """
    query_obj = samples_instance.queries[0]
    sql = samples_instance.datasource.get_query_str(query_obj.to_dict())
    if not sql:
        QueryCacheManager.delete(count_star_data.get("cache_key"), CacheRegion.DATA)
        raise DatasetSamplesFailedError("Empty samples query")

    engine_spec = datasource.database.db_engine_spec
    rows, colnames = engine_spec.fetch_data_with_cursor(
        database=datasource.database,
        sql=sql,
        page_index=page_index,
        page_size=page_size,
    )

    df = pd.DataFrame(rows, columns=colnames)
    coltypes = extract_dataframe_dtypes(df, datasource)

    return {
        "data": df.to_dict(orient="records"),
        "colnames": colnames,
        "collabels": extract_display_labels({}, colnames, datasource),
        "coltypes": coltypes,
        "status": QueryStatus.SUCCESS,
    }

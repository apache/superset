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
import re
import time
from typing import Any, Callable, TYPE_CHECKING

from flask_babel import _

from superset.common.chart_data import ChartDataResultType
from superset.common.chart_data_timing import (
    QueryAcquisitionTiming,
    QueryDataResult,
    QueryTiming,
)
from superset.common.db_query_status import QueryStatus
from superset.exceptions import QueryObjectValidationError, SupersetParseError
from superset.explorables.base import Explorable
from superset.utils.core import (
    extract_column_dtype,
    extract_dataframe_dtypes,
    ExtraFiltersReasonType,
    get_column_name,
    get_time_filter_status,
)
from superset.utils.currency import (
    detect_currency,
    detect_currency_from_df,
    has_auto_currency_in_column_config,
)
from superset.utils.timing_metrics import timed

if TYPE_CHECKING:
    from superset.common.query_context import QueryContext
    from superset.common.query_object import QueryObject


def _get_datasource(query_context: QueryContext, query_obj: QueryObject) -> Explorable:
    return query_obj.datasource or query_context.datasource


def _get_columns(
    query_context: QueryContext, query_obj: QueryObject, _: bool
) -> dict[str, Any]:
    datasource = _get_datasource(query_context, query_obj)
    return {
        "data": [
            {
                "column_name": col.column_name,
                "verbose_name": col.verbose_name,
                "dtype": extract_column_dtype(col),
            }
            for col in datasource.columns
        ]
    }


def _get_timegrains(
    query_context: QueryContext, query_obj: QueryObject, _: bool
) -> dict[str, Any]:
    datasource = _get_datasource(query_context, query_obj)
    # Use the new get_time_grains() method from Explorable protocol
    grains = datasource.get_time_grains()
    return {"data": grains}


def _filter_status(
    datasource: Explorable,
    query_obj: QueryObject,
    applied_filter_columns: list[Any],
    rejected_filter_columns: list[Any],
) -> dict[str, Any]:
    """Describe which of the query's filters reached the generated SQL.

    Used by both SQL-only and data-bearing results so the public filter status
    and the datasource-only rejection carrier cannot diverge.
    """
    applied_time_columns, rejected_time_columns = get_time_filter_status(
        datasource, query_obj.applied_time_extras
    )
    return {
        "applied_filters": [
            {"column": get_column_name(col)} for col in applied_filter_columns
        ]
        + applied_time_columns,
        "rejected_filters": [
            {
                "reason": ExtraFiltersReasonType.COL_NOT_IN_DATASOURCE,
                "column": get_column_name(col),
            }
            for col in rejected_filter_columns
        ]
        + rejected_time_columns,
        # Keep the datasource rejection origin available to consumers that
        # must distinguish it from temporal pseudo-filter status above.
        "rejected_filter_columns": [
            get_column_name(col) for col in rejected_filter_columns
        ],
    }


def _get_query(
    query_context: QueryContext,
    query_obj: QueryObject,
    _: bool,
) -> dict[str, Any]:
    datasource = _get_datasource(query_context, query_obj)
    result = {"language": datasource.query_language}
    try:
        # Prefer the extended form so the rejected/applied filter columns the
        # datasource computed while building the query are not discarded: a
        # filter silently dropped during query construction is otherwise
        # invisible to anyone requesting only the SQL. Datasources that do not
        # implement it (e.g. semantic layers) keep the plain string form.
        if get_query_str_extended := getattr(
            datasource, "get_query_str_extended", None
        ):
            extended = get_query_str_extended(query_obj.to_dict())
            result["query"] = extended.full_sql
            result.update(
                _filter_status(
                    datasource,
                    query_obj,
                    extended.applied_filter_columns,
                    extended.rejected_filter_columns,
                )
            )
        else:
            result["query"] = datasource.get_query_str(query_obj.to_dict())
    except QueryObjectValidationError as err:
        # Validation errors (missing required fields, invalid config)
        # No SQL was generated
        result["error"] = err.message
    except SupersetParseError as err:
        # Parsing errors (SQL optimization/parsing failed)
        # SQL was generated but couldn't be optimized - show both
        if err.error.extra and (sql := err.error.extra.get("sql")) is not None:
            result["query"] = sql
        result["error"] = err.error.message
    return result


def _detect_currency(
    query_context: QueryContext,
    query_obj: QueryObject,
    datasource: Explorable,
    df: Any = None,
) -> str | None:
    """
    Detect currency from filtered data for AUTO mode currency formatting.

    First attempts to detect from the provided dataframe if the currency
    column is present. Falls back to a separate query only when needed.

    Checks both top-level currency_format (used by Pie, Timeseries, etc.)
    and column_config (used by Table charts) for AUTO currency settings.

    :param query_context: The query context with form_data containing currency_format
    :param query_obj: The original query object with filters
    :param datasource: The datasource being queried
    :param df: Optional dataframe to detect currency from (avoids extra query)
    :return: ISO 4217 currency code (e.g., "USD") or None
    """
    form_data = query_context.form_data or {}

    # Check top-level currency_format (for Pie, Timeseries, etc.)
    currency_format = form_data.get("currency_format", {})
    top_level_auto = (
        isinstance(currency_format, dict) and currency_format.get("symbol") == "AUTO"
    )

    # Check column_config (for Table charts)
    column_config_auto = has_auto_currency_in_column_config(form_data)

    # Only detect if AUTO is configured somewhere
    if not top_level_auto and not column_config_auto:
        return None

    currency_column = getattr(datasource, "currency_code_column", None)
    if not currency_column:
        return None

    if df is not None and currency_column in df.columns:
        return detect_currency_from_df(df, currency_column)

    return detect_currency(
        datasource=datasource,
        filters=query_obj.filter,
        granularity=query_obj.granularity,
        from_dttm=query_obj.from_dttm,
        to_dttm=query_obj.to_dttm,
        extras=query_obj.extras,
    )


def _get_full_with_timing(
    query_context: QueryContext,
    query_obj: QueryObject,
    force_cached: bool | None = False,
) -> tuple[dict[str, Any], QueryAcquisitionTiming, int]:
    acquired = query_context.get_df_payload_result(query_obj, force_cached=force_cached)
    payload_assembly_start_ns = time.perf_counter_ns()
    with timed("chart_data.query.materialize"):
        payload = _materialize_full_payload(query_context, query_obj, acquired.payload)
    payload_assembly_ns = max(0, time.perf_counter_ns() - payload_assembly_start_ns)
    return payload, acquired.timing, payload_assembly_ns


def _materialize_full_payload(
    query_context: QueryContext,
    query_obj: QueryObject,
    payload: dict[str, Any],
) -> dict[str, Any]:
    datasource = _get_datasource(query_context, query_obj)
    result_type = query_obj.result_type or query_context.result_type
    df = payload["df"]
    status = payload["status"]
    if status != QueryStatus.FAILED:
        payload["colnames"] = list(df.columns)
        payload["indexnames"] = list(df.index)
        payload["coltypes"] = extract_dataframe_dtypes(df, datasource)
        payload["data"] = query_context.get_data(df, payload["coltypes"])
        payload["result_format"] = query_context.result_format
        payload["detected_currency"] = _detect_currency(
            query_context, query_obj, datasource, df
        )
    del payload["df"]

    applied_filter_columns = payload.get("applied_filter_columns", [])
    rejected_filter_columns = payload.get("rejected_filter_columns", [])
    del payload["applied_filter_columns"]
    del payload["rejected_filter_columns"]
    payload.update(
        _filter_status(
            datasource,
            query_obj,
            applied_filter_columns,
            rejected_filter_columns,
        )
    )

    if result_type == ChartDataResultType.RESULTS and status != QueryStatus.FAILED:
        return {
            "data": payload.get("data"),
            "colnames": payload.get("colnames"),
            "coltypes": payload.get("coltypes"),
            "rowcount": payload.get("rowcount"),
            "sql_rowcount": payload.get("sql_rowcount"),
            "detected_currency": payload.get("detected_currency"),
            "semantic_cache_status": payload.get("semantic_cache_status"),
        }
    return payload


def _prepare_samples_query(
    query_context: QueryContext,
    query_obj: QueryObject,
) -> QueryObject:
    datasource = _get_datasource(query_context, query_obj)
    query_obj = copy.copy(query_obj)
    query_obj.is_timeseries = False
    query_obj.orderby = []
    query_obj.metrics = None
    query_obj.post_processing = []
    # Mark the query as system-authored sampling so query generation may apply
    # the engine's bounded-read override (physical datasets only). The shallow
    # copy above shares the extras dict with the original query object, so
    # build a new dict instead of mutating in place.
    query_obj.extras = {**(query_obj.extras or {}), "system_sampling": True}
    qry_obj_cols = []
    for o in datasource.columns:
        if isinstance(o, dict):
            if column_name := o.get("column_name"):
                qry_obj_cols.append(column_name)
        else:
            qry_obj_cols.append(o.column_name)
    query_obj.columns = qry_obj_cols
    query_obj.from_dttm = None
    query_obj.to_dttm = None
    return query_obj


# Column type families that engines commonly cannot use in an ORDER BY (e.g.
# BigQuery rejects JSON, ARRAY, STRUCT and GEOGRAPHY). The raw type string is
# matched because the generic type is not populated for these types on every
# engine. Types that could not be reflected are stored as ``UNKNOWN`` (e.g.
# physical BigQuery JSON/GEOGRAPHY or Oracle XMLTYPE columns) and are skipped
# too, since they are frequently unorderable. The match is anchored to the
# start of the type string and to a word boundary so orderable types that
# merely contain one of these words (e.g. ``JSONB``, ``INTEGER[]``, ``bitmap``)
# stay eligible: a false positive only matters when it excludes every column,
# in which case ordering is dropped.
_UNORDERABLE_COLUMN_TYPE_PATTERN = re.compile(
    r"^\s*(json|array|struct|record|map|geography|geometry|xml(?:type)?|unknown)\b",
    re.IGNORECASE,
)


def _is_orderable_column_type(column_type: Any) -> bool:
    """
    Whether a column can be used in ``ORDER BY``, judged from its raw type string.

    Unknown types (missing or non-string) are treated as orderable.
    """
    if not isinstance(column_type, str):
        return True
    return _UNORDERABLE_COLUMN_TYPE_PATTERN.search(column_type) is None


def _prepare_drill_detail_query(
    query_context: QueryContext,
    query_obj: QueryObject,
) -> QueryObject:
    # todo(yongjie): Remove this function,
    #  when determining whether samples should be applied to the time filter.
    datasource = _get_datasource(query_context, query_obj)
    # Refuse for datasource types that don't model raw rows (e.g. semantic
    # views). Mirrors the ``supports_samples`` gate on the ``/samples``
    # endpoint so drill-detail is hard-blocked on the backend, not just
    # hidden in the frontend menu. Defaults to ``True`` for any datasource
    # class that doesn't explicitly opt out.
    if not getattr(datasource, "supports_drill_to_detail", True):
        raise QueryObjectValidationError(
            _("Drill to detail is not available for this datasource type.")
        )
    query_obj = copy.copy(query_obj)
    query_obj.is_timeseries = False
    query_obj.metrics = None
    query_obj.post_processing = []
    qry_obj_cols = []
    orderable_cols = []
    for o in datasource.columns:
        if isinstance(o, dict):
            column_name = o.get("column_name")
            column_type = o.get("type")
            if not column_name:
                continue
        else:
            column_name = o.column_name
            column_type = getattr(o, "type", None)
        qry_obj_cols.append(column_name)
        if _is_orderable_column_type(column_type):
            orderable_cols.append(column_name)
    query_obj.columns = qry_obj_cols
    # Order by the first orderable column so paging is deterministic; some
    # engines (e.g. MSSQL) require an ORDER BY when paging with an OFFSET.
    query_obj.orderby = [(orderable_cols[0], True)] if orderable_cols else []
    if not orderable_cols:
        # Without any ordering, engines that reject OFFSET paging unordered
        # (e.g. SQL Server) need a placeholder ORDER BY. Mark the query so
        # query generation can apply the engine's fallback. The shallow copy
        # above shares the extras dict with the original query object, so
        # build a new dict instead of mutating in place.
        query_obj.extras = {**(query_obj.extras or {}), "offset_order_fallback": True}
    return query_obj


_metadata_result_type_functions: dict[
    ChartDataResultType, Callable[[QueryContext, QueryObject, bool], dict[str, Any]]
] = {
    ChartDataResultType.COLUMNS: _get_columns,
    ChartDataResultType.TIMEGRAINS: _get_timegrains,
    ChartDataResultType.QUERY: _get_query,
}


_data_result_type_preparers: dict[
    ChartDataResultType,
    Callable[[QueryContext, QueryObject], QueryObject] | None,
] = {
    ChartDataResultType.SAMPLES: _prepare_samples_query,
    ChartDataResultType.FULL: None,
    ChartDataResultType.RESULTS: None,
    # Post-processing is visualization-specific, so full data is returned and
    # transformed later with the chart context.
    ChartDataResultType.POST_PROCESSED: None,
    ChartDataResultType.DRILL_DETAIL: _prepare_drill_detail_query,
}


def _metadata_timing(total_ns: int) -> QueryTiming:
    return QueryTiming(
        query_planning_ns=None,
        cache_resolution_ns=None,
        data_acquisition_ns=None,
        payload_assembly_ns=None,
        total_ns=total_ns,
    )


def get_query_results(
    result_type: ChartDataResultType,
    query_context: QueryContext,
    query_obj: QueryObject,
    force_cached: bool,
) -> dict[str, Any]:
    """Return the legacy payload-only view of a chart-data result.

    This compatibility wrapper deliberately discards the typed timing sidecar
    returned by :func:`get_query_results_with_timing`.

    :param result_type: the type of result to return
    :param query_context: query context to which the query object belongs
    :param query_obj: query object for which to retrieve the results
    :param force_cached: should results be forcefully retrieved from cache
    :raises QueryObjectValidationError: if an unsupported result type is requested
    :return: JSON serializable result payload
    """
    return get_query_results_with_timing(
        result_type,
        query_context,
        query_obj,
        force_cached,
    ).payload


def get_query_results_with_timing(
    result_type: ChartDataResultType,
    query_context: QueryContext,
    query_obj: QueryObject,
    force_cached: bool,
) -> QueryDataResult:
    """
    Return result payload and timing without storing timing in the payload.

    The total interval begins before result-family preparation and dispatch.
    Metadata result types do not acquire dataframe state, so their phase values
    are null while the measured total remains available.
    """
    started_ns = time.perf_counter_ns()
    if result_func := _metadata_result_type_functions.get(result_type):
        payload = result_func(query_context, query_obj, force_cached)
        total_ns = max(0, time.perf_counter_ns() - started_ns)
        return QueryDataResult(payload=payload, timing=_metadata_timing(total_ns))

    if result_type not in _data_result_type_preparers:
        raise QueryObjectValidationError(
            _("Invalid result type: %(result_type)s", result_type=result_type)
        )

    if preparer := _data_result_type_preparers[result_type]:
        query_obj = preparer(query_context, query_obj)

    payload, acquisition_timing, action_assembly_ns = _get_full_with_timing(
        query_context,
        query_obj,
        force_cached,
    )
    total_ns = max(0, time.perf_counter_ns() - started_ns)
    return QueryDataResult(
        payload=payload,
        timing=QueryTiming(
            query_planning_ns=acquisition_timing.query_planning_ns,
            cache_resolution_ns=acquisition_timing.cache_resolution_ns,
            data_acquisition_ns=acquisition_timing.data_acquisition_ns,
            payload_assembly_ns=(
                acquisition_timing.payload_assembly_ns + action_assembly_ns
            ),
            total_ns=total_ns,
        ),
    )

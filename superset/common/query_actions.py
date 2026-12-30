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
import datetime as dt
import time
from collections.abc import Callable
from typing import Any, TYPE_CHECKING
from zoneinfo import ZoneInfo

import pandas as pd
from flask_babel import _

from superset.common.chart_data import ChartDataResultType
from superset.common.chart_data_timing import (
    QueryAcquisitionTiming,
    QueryDataResult,
    QueryTiming,
)
from superset.common.db_query_status import QueryStatus
from superset.common.utils.time_range_utils import get_zone_from_datasource
from superset.exceptions import QueryObjectValidationError, SupersetParseError
from superset.explorables.base import Explorable
from superset.utils.core import (
    DTTM_ALIAS,
    extract_column_dtype,
    extract_dataframe_dtypes,
    extract_display_labels,
    ExtraFiltersReasonType,
    get_base_axis_labels,
    get_column_name,
    get_time_filter_status,
)
from superset.utils.currency import (
    detect_currency,
    detect_currency_from_df,
    has_auto_currency_in_column_config,
)
from superset.utils.temporal_semantics import (
    instant_with_offset,
    is_hour_or_less,
    local_with_offset,
    series_to_local,
    SPLIT_HOURS_KEY,
    TemporalSemantics,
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


def _semantic_null_metric_warning(
    datasource: Explorable, query_obj: QueryObject, df: pd.DataFrame
) -> str | None:
    """Describe an all-NULL metric row without inferring source-row absence."""
    # Avoid app-init regression: semantic model fields require initialized encryption.
    from superset.semantic_layers.exceptions import SemanticLayerExecutionError
    from superset.semantic_layers.models import SemanticView

    if (
        not isinstance(datasource, SemanticView)
        or query_obj.columns
        or query_obj.is_timeseries
        or not query_obj.metrics
        or len(df) != 1
        or set(df.columns) != set(query_obj.metric_names)
        or not df.isna().all().all()
    ):
        return None
    try:
        if datasource.has_only_numeric_metrics(query_obj.metric_names):
            return _("No numeric metric values returned for this range.")
    except (QueryObjectValidationError, SemanticLayerExecutionError):
        # Advisory metadata failures must not discard already-acquired data.
        return None
    return None


def selected_column_names(query_obj: QueryObject) -> set[str]:
    """
    The columns of the dataset that a query selects under their own name.

    By what is selected and not by what is returned, because a metric or an
    expression can have the name of a column.
    """
    names = set()
    for column in query_obj.columns:
        name = column.get("sqlExpression") if isinstance(column, dict) else column
        if isinstance(name, str) and get_column_name(column) == name:
            names.add(name)
    return names - set(query_obj.metric_names)


def _unconverted_temporal_labels(
    datasource: Explorable, query_obj: QueryObject, df: pd.DataFrame
) -> list[str]:
    """Temporal columns of ``df`` that ``normalize_df`` left in the database's
    own time zone: the plain datetime columns it neither parses nor offsets."""
    collect = getattr(datasource, "_collect_dttm_labels", None)
    get_column = getattr(datasource, "get_column", None)
    if not callable(collect) or not callable(get_column):
        return []
    handled = {label for label, _fmt in collect(query_obj)}
    is_date_only = getattr(datasource, "_is_date_only_column", None)
    selected = selected_column_names(query_obj)
    labels: list[str] = []
    for label in df.columns:
        if label in handled or label not in selected or not (col := get_column(label)):
            continue
        is_dttm = (
            col.get("is_dttm") if isinstance(col, dict) else getattr(col, "is_dttm", 0)
        )
        if not is_dttm or (callable(is_date_only) and is_date_only(label)):
            continue
        series = df[label]
        if pd.api.types.is_datetime64_any_dtype(series) or (
            pd.api.types.is_object_dtype(series)
            and series.notna().any()
            and all(isinstance(v, dt.datetime) for v in series.dropna())
        ):
            labels.append(label)
    return labels


def _localize_row_level_temporal_columns(
    datasource: Explorable, query_obj: QueryObject, df: pd.DataFrame
) -> pd.DataFrame:
    """Show the temporal columns of the dataset in its zone in a row-level result.

    A metric such as ``MAX(ts)``, or a column under a custom label, keeps the stored
    value, as it does in a chart.

    ``normalize_df`` converts only the columns it parses, which would leave two
    zones side by side in one result. A naive value is UTC, an aware one is
    converted from its own zone, and dates are left alone.
    """
    tz = get_zone_from_datasource(datasource)
    if tz is None or df.empty:
        return df
    labels = _unconverted_temporal_labels(datasource, query_obj, df)
    if not labels:
        return df
    df = df.copy()
    for label in labels:
        series = df[label]
        if pd.api.types.is_object_dtype(series):
            series = pd.to_datetime(series, utc=True, errors="coerce")
        if not series.notna().any():
            continue
        df[label] = series_to_local(series, tz)
    return df


def _instant_labels(
    query_obj: QueryObject, df: pd.DataFrame, semantics: TemporalSemantics
) -> list[str]:
    """Buckets of ``df`` that are instants, because an hour repeats in them."""
    if not (query_obj.extras or {}).get(SPLIT_HOURS_KEY):
        return []
    return [
        label
        for label, dtype in df.dtypes.items()
        if isinstance(dtype, pd.DatetimeTZDtype)
        and str(dtype.tz) == semantics.zone_name
    ]


def _local_temporal_labels(
    datasource: Explorable, query_obj: QueryObject, df: pd.DataFrame
) -> list[str]:
    """Columns of ``df`` that ``normalize_df`` returned on the clock of the dataset."""
    collect = getattr(datasource, "_collect_dttm_labels", None)
    is_date_only = getattr(datasource, "_is_date_only_column", None)
    if not callable(collect) or not callable(is_date_only):
        return []
    sources = {label: label for label, _fmt in collect(query_obj)}
    if query_obj.granularity:
        sources[DTTM_ALIAS] = query_obj.granularity
    return [
        label
        for label in df.columns
        if label in sources and not is_date_only(sources[label])
    ]


def _long_bucket_labels(query_obj: QueryObject, local: list[str]) -> list[str]:
    """
    The columns of ``local`` that hold buckets longer than an hour.

    Such a bucket starts at the first of the two times when clocks repeat its start.
    """
    grain = (query_obj.extras or {}).get("time_grain_sqla")
    if not grain or is_hour_or_less(grain):
        return []
    axes = {DTTM_ALIAS, query_obj.granularity, *get_base_axis_labels(query_obj.columns)}
    return [label for label in local if label in axes]


def _with_utc_offsets(
    query_obj: QueryObject,
    df: pd.DataFrame,
    zone: ZoneInfo,
    instants: list[str],
    local: list[str],
) -> pd.DataFrame:
    """
    The times of an exported file as text with their UTC offset.

    :param instants: columns that hold instants, so every offset is known
    :param local: columns that already hold wall clock times in ``zone``
    """
    long_buckets = _long_bucket_labels(query_obj, local)

    def as_text(value: Any, label: str) -> Any:
        if not isinstance(value, dt.datetime) or pd.isna(value):
            return value
        if isinstance(value, pd.Timestamp):
            value = value.to_pydatetime(warn=False)
        if label in instants or value.tzinfo:
            return instant_with_offset(value, zone)
        return local_with_offset(value, zone, label in long_buckets)

    df = df.copy()
    for label in [*instants, *local]:
        if pd.api.types.is_datetime64_any_dtype(df[label]) or (
            pd.api.types.is_object_dtype(df[label])
        ):
            texts = [as_text(value, label) for value in df[label]]
            df[label] = pd.Series(texts, index=df.index, dtype=object)
    return df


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
        semantics = getattr(datasource, "temporal_semantics", None)
        if not isinstance(semantics, TemporalSemantics):
            semantics = None
        zone = semantics.zone if semantics else None
        instants = (
            _unconverted_temporal_labels(datasource, query_obj, df) if zone else []
        )
        local = _local_temporal_labels(datasource, query_obj, df) if zone else []
        buckets = (
            _instant_labels(query_obj, df, semantics) if semantics and zone else []
        )
        instants = list(dict.fromkeys([*instants, *buckets]))
        local = [label for label in local if label not in buckets]
        # The data table of a chart shows text as it is.
        as_text = zone is not None and (
            query_context.writes_file
            or (bool(buckets) and result_type == ChartDataResultType.RESULTS)
        )
        if zone and as_text:
            df = _with_utc_offsets(query_obj, df, zone, instants, local)
        else:
            df = _localize_row_level_temporal_columns(datasource, query_obj, df)
        payload["df"] = df
        if semantics and (labels := [*instants, *local]):
            payload["column_timezones"] = dict.fromkeys(labels, semantics.zone_name)
            if buckets and not as_text:
                payload["instant_columns"] = buckets
            if long_buckets := _long_bucket_labels(query_obj, local):
                payload["long_bucket_columns"] = long_buckets
        payload["colnames"] = list(df.columns)
        payload["indexnames"] = list(df.index)
        payload["coltypes"] = extract_dataframe_dtypes(df, datasource)
        payload["collabels"] = extract_display_labels(
            payload.get("label_map") or {}, payload["colnames"], datasource
        )
        payload["data"] = query_context.get_data(df, payload["coltypes"])
        payload["result_format"] = query_context.result_format
        payload["detected_currency"] = _detect_currency(
            query_context, query_obj, datasource, df
        )
        guidance: str | None = _semantic_null_metric_warning(datasource, query_obj, df)
        if guidance:
            payload["warning"] = "\n".join(
                text for text in (payload.get("warning"), guidance) if text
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
            "collabels": payload.get("collabels"),
            "coltypes": payload.get("coltypes"),
            "rowcount": payload.get("rowcount"),
            "sql_rowcount": payload.get("sql_rowcount"),
            "detected_currency": payload.get("detected_currency"),
            "semantic_cache_status": payload.get("semantic_cache_status"),
            **{
                key: payload[key]
                for key in ("warning", "column_timezones")
                if payload.get(key)
            },
        }
    return payload


def validate_samples_query(
    query_context: QueryContext,
    query_obj: QueryObject,
) -> None:
    """Refuse samples for a source that does not support them."""
    if not getattr(_get_datasource(query_context, query_obj), "supports_samples", True):
        raise QueryObjectValidationError(
            _("Samples are not available for this datasource type.")
        )


def _prepare_samples_query(
    query_context: QueryContext,
    query_obj: QueryObject,
) -> QueryObject:
    validate_samples_query(query_context, query_obj)
    datasource = _get_datasource(query_context, query_obj)
    query_obj = copy.copy(query_obj)
    query_obj.is_timeseries = False
    query_obj.orderby = []
    query_obj.metrics = None
    query_obj.is_window_totals = False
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


def validate_drill_detail_query(
    query_context: QueryContext,
    query_obj: QueryObject,
) -> None:
    """Refuse drill to detail for a source that does not support it."""
    if not getattr(
        _get_datasource(query_context, query_obj), "supports_drill_to_detail", True
    ):
        raise QueryObjectValidationError(
            _("Drill to detail is not available for this datasource type.")
        )


def validate_raw_row_support(query_context: QueryContext) -> None:
    """
    Refuse the context's samples and drill to detail queries on a source
    that does not support them. A query's own result type wins over the
    context's.
    """
    query_obj: QueryObject
    for query_obj in query_context.queries:
        result_type: ChartDataResultType = (
            query_obj.result_type or query_context.result_type
        )
        if result_type == ChartDataResultType.SAMPLES:
            validate_samples_query(query_context, query_obj)
        elif result_type == ChartDataResultType.DRILL_DETAIL:
            validate_drill_detail_query(query_context, query_obj)


def _prepare_drill_detail_query(
    query_context: QueryContext,
    query_obj: QueryObject,
) -> QueryObject:
    # todo(yongjie): Remove this function,
    #  when determining whether samples should be applied to the time filter.
    validate_drill_detail_query(query_context, query_obj)
    datasource: Explorable = _get_datasource(query_context, query_obj)
    query_obj = copy.copy(query_obj)
    query_obj.is_timeseries = False
    query_obj.metrics = None
    query_obj.is_window_totals = False
    query_obj.post_processing = []
    qry_obj_cols = []
    for o in datasource.columns:
        if isinstance(o, dict):
            if column_name := o.get("column_name"):
                qry_obj_cols.append(column_name)
        else:
            qry_obj_cols.append(o.column_name)
    query_obj.columns = qry_obj_cols
    query_obj.orderby = [(query_obj.columns[0], True)]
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

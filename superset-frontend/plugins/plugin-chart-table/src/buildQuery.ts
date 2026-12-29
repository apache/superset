/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */
import { t } from '@apache-superset/core/translation';
import {
  AdhocColumn,
  BuildQuery,
  DatasourceType,
  PostProcessingContribution,
  PostProcessingRule,
  QueryFormOrderBy,
  QueryMode,
  QueryObject,
  buildQueryContext,
  ensureIsArray,
  getColumnLabel,
  getMetricLabel,
  isPhysicalColumn,
  removeDuplicates,
  stringifyWithBigInt,
} from '@superset-ui/core';

import {
  getTotalsMetrics,
  omitDormantTimeGrain,
  isTimeComparisonWithPercentMetrics,
  timeCompareOperator,
  toTotalsAggregate,
} from '@superset-ui/chart-controls';
import { isEmpty } from 'lodash-es';
import { TableChartFormData } from './types';
import { updateTableOwnState } from './DataTable/utils/externalAPIs';

/**
 * Infer query mode from form data. If `all_columns` is set, then raw records mode,
 * otherwise defaults to aggregation mode.
 *
 * The same logic is used in `controlPanel` with control values as well.
 */
export function getQueryMode(formData: TableChartFormData) {
  const { query_mode: mode } = formData;
  if (mode === QueryMode.Aggregate || mode === QueryMode.Raw) {
    return mode;
  }
  const rawColumns = formData?.all_columns;
  const hasRawColumns = rawColumns && rawColumns.length > 0;
  return hasRawColumns ? QueryMode.Raw : QueryMode.Aggregate;
}

export const buildQuery: BuildQuery<TableChartFormData> = (
  formData: TableChartFormData,
  options,
) => {
  const {
    percent_metrics: percentMetrics,
    // A missing direction takes the control's default, descending, as the
    // server does. A saved null stays falsy and sorts ascending.
    order_desc: orderDesc = true,
    extra_form_data,
  } = formData;
  const queryMode = getQueryMode(formData);
  const isSemanticView = formData.datasource?.endsWith(
    `__${DatasourceType.SemanticView}`,
  );
  const [sortByMetric] = ensureIsArray(formData.timeseries_limit_metric);
  const time_grain_sqla =
    extra_form_data?.time_grain_sqla || formData.time_grain_sqla;
  let formDataCopy = formData;
  // never include time in raw records mode
  if (queryMode === QueryMode.Raw) {
    formDataCopy = {
      ...formData,
      include_time: false,
    };
  }

  const addComparisonPercentMetrics = (metrics: string[], suffixes: string[]) =>
    metrics.reduce<string[]>((acc, metric) => {
      const newMetrics = suffixes.map(suffix => `${metric}__${suffix}`);
      return acc.concat([metric, ...newMetrics]);
    }, []);

  const context = buildQueryContext(formDataCopy, baseQueryObject => {
    let { metrics, orderby = [], columns = [] } = baseQueryObject;
    const { extras = {} } = baseQueryObject;
    const postProcessing: PostProcessingRule[] = [];
    // Capture the percent-metric `contribution` rule so it can be reused for
    // the totals query below. Without it the totals row's percent-metric
    // columns are keyed `metric` instead of `%metric`, so the footer renders
    // 0.000%. We reuse only this rule and not the full `postProcessing` array,
    // which may also contain a time-comparison operator that must not run on
    // the single totals row.
    let contributionPostProcessing: PostProcessingContribution | undefined;
    const nonCustomNorInheritShifts = ensureIsArray(
      formData.time_compare,
    ).filter((shift: string) => shift !== 'custom' && shift !== 'inherit');
    const customOrInheritShifts = ensureIsArray(formData.time_compare).filter(
      (shift: string) => shift === 'custom' || shift === 'inherit',
    );

    // Percent metrics are compared too, so a chart with only percent metrics
    // still requests the time offsets. They join `metrics` only further down,
    // in aggregate mode, so they're added here for the check.
    const isComparing = isTimeComparisonWithPercentMetrics(
      formData,
      baseQueryObject,
      queryMode === QueryMode.Aggregate ? percentMetrics : undefined,
    );

    let timeOffsets: string[] = [];

    // Shifts for non-custom or non inherit time comparison
    if (isComparing && !isEmpty(nonCustomNorInheritShifts)) {
      timeOffsets = nonCustomNorInheritShifts;
    }

    // Shifts for custom or inherit time comparison
    if (isComparing && !isEmpty(customOrInheritShifts)) {
      if (customOrInheritShifts.includes('custom')) {
        timeOffsets = timeOffsets.concat([formData.start_date_offset]);
      }
      if (customOrInheritShifts.includes('inherit')) {
        timeOffsets = timeOffsets.concat(['inherit']);
      }
    }

    if (
      extra_form_data?.time_compare &&
      !timeOffsets.includes(extra_form_data.time_compare)
    ) {
      timeOffsets = [extra_form_data.time_compare];
    }

    if (queryMode === QueryMode.Aggregate) {
      metrics = metrics || [];
      // override orderby with timeseries metric when in aggregation mode
      if (sortByMetric) {
        orderby = [[sortByMetric, !orderDesc]];
      } else if (metrics?.length > 0) {
        // default to ordering by first metric in descending order
        // when no "sort by" metric is set (regardless if "SORT DESC" is set to true)
        orderby = [[metrics[0], false]];
      } else if (isSemanticView) {
        orderby = [];
      }
      // add postprocessing for percent metrics only when in aggregation mode
      if (percentMetrics && percentMetrics.length > 0) {
        const percentMetricsLabelsWithTimeComparison = isComparing
          ? addComparisonPercentMetrics(
              percentMetrics.map(getMetricLabel),
              timeOffsets,
            )
          : percentMetrics.map(getMetricLabel);

        const percentMetricLabels = removeDuplicates(
          percentMetricsLabelsWithTimeComparison,
        );
        metrics = removeDuplicates(
          metrics.concat(percentMetrics),
          getMetricLabel,
        );

        contributionPostProcessing = {
          operation: 'contribution',
          options: {
            columns: percentMetricLabels,
            rename_columns: percentMetricLabels.map(m => `%${m}`),
          },
        };
        postProcessing.push(contributionPostProcessing);
      }

      // Add the operator for the time comparison if some is selected. It
      // compares the regular metrics only; the table compares percent metrics
      // itself, from the `%metric__offset` columns built above.
      if (!isEmpty(timeOffsets)) {
        postProcessing.push(timeCompareOperator(formData, baseQueryObject));
      }

      const temporalColumnsLookup = formData?.temporal_columns_lookup;
      let firstTemporalColumn: AdhocColumn | undefined;
      columns = columns.map(col => {
        if (
          isPhysicalColumn(col) &&
          time_grain_sqla &&
          temporalColumnsLookup?.[col]
        ) {
          const temporalColumn: AdhocColumn = {
            timeGrain: time_grain_sqla,
            columnType: 'BASE_AXIS',
            sqlExpression: col,
            label: col,
            expressionType: 'SQL',
            isColumnReference: true,
          };
          firstTemporalColumn ??= temporalColumn;
          return temporalColumn;
        }
        return col;
      });

      if (firstTemporalColumn) {
        columns = [
          firstTemporalColumn,
          ...columns.filter(column => column !== firstTemporalColumn),
        ];
      }
    }

    const moreProps: Partial<QueryObject> = {};
    const ownState = options?.ownState ?? {};
    // Server pagination sizing, shared between the per-page request below and
    // the filter-change reset further down.
    const pageSize =
      Number(ownState.pageSize ?? formDataCopy.server_page_length) || 0;
    const configuredRowLimit = Number(formDataCopy.row_limit) || 0;
    // row_limit for the first page, capped by the configured row limit. Used
    // when a filter change resets pagination back to page 0.
    const firstPageRowLimit =
      configuredRowLimit > 0
        ? Math.min(pageSize, configuredRowLimit)
        : pageSize;
    // Build Query flag to check if its for either download as csv, excel or json
    const isDownloadQuery =
      ['csv', 'xlsx'].includes(formData?.result_format || '') ||
      (formData?.result_format === 'json' &&
        formData?.result_type === 'results');

    if (isDownloadQuery) {
      moreProps.row_limit =
        formDataCopy.row_limit != null
          ? Number(formDataCopy.row_limit)
          : undefined;
      moreProps.row_offset = 0;
    }

    if (!isDownloadQuery && formDataCopy.server_pagination) {
      // Never page past the configured row limit. Clamping the page to the last
      // one that still falls within the limit keeps the request inside the cap
      // and avoids emitting row_limit: 0, which the backend treats as
      // "no limit" rather than "no rows" (see helpers.py get_sqla_query).
      const lastPage =
        configuredRowLimit > 0 && pageSize > 0
          ? Math.max(Math.ceil(configuredRowLimit / pageSize) - 1, 0)
          : Number(ownState.currentPage) || 0;
      const currentPage = Math.min(Number(ownState.currentPage) || 0, lastPage);
      const rowOffset = currentPage * pageSize;
      const remainingRows =
        configuredRowLimit > 0
          ? Math.max(configuredRowLimit - rowOffset, 0)
          : pageSize;

      moreProps.row_limit =
        configuredRowLimit > 0 ? Math.min(pageSize, remainingRows) : pageSize;
      moreProps.row_offset = rowOffset;
    }

    // getting sort by in case of server pagination from own state
    let sortByFromOwnState: QueryFormOrderBy[] | undefined;
    // Saved state can hold a malformed first entry, so read it defensively.
    const { key, desc } = ensureIsArray(ownState?.sortBy)[0] ?? {};
    if (typeof key === 'string') {
      const metricLabels = ensureIsArray(metrics).map(getMetricLabel);
      // A percent metric `%metric` sorts by `metric`: the same order while the
      // metric's total is positive, which covers the usual case.
      const findMetric = (metricKey: string) =>
        metricLabels.find(metric => metric === metricKey) ??
        metricLabels.find(metric => `%${metric}` === metricKey);
      // With time comparison the table shows "Main <metric>" next to the
      // "#", "△" and "%" comparison columns. "Main" is the metric itself, so it
      // can sort on the server. The comparison columns are computed after the
      // query runs, so the table doesn't offer sorting on them.
      const mainPrefix = [`${t('Main')} `, 'Main '].find(prefix =>
        key.startsWith(prefix),
      );
      const label =
        [
          ...columns,
          ...ensureIsArray(formData.extra_form_data?.interactive_groupby),
        ]
          .map(getColumnLabel)
          .find(column => column === key) ??
        findMetric(key) ??
        (isComparing && mainPrefix
          ? findMetric(key.slice(mainPrefix.length))
          : undefined);
      // the chart may no longer have the column
      if (label) {
        sortByFromOwnState = [[label, !desc]];
      }
    }

    const requestedOrderby =
      formData.server_pagination && sortByFromOwnState
        ? sortByFromOwnState
        : orderby;
    const selectedColumns = new Set(
      (baseQueryObject.columns || []).filter(isPhysicalColumn),
    );
    const sortableSemanticFields = new Set([
      ...selectedColumns,
      ...(queryMode === QueryMode.Aggregate
        ? (metrics || []).map(getMetricLabel)
        : []),
    ]);
    const effectiveOrderby =
      isSemanticView &&
      (queryMode === QueryMode.Raw ||
        (formData.server_pagination && sortByFromOwnState))
        ? requestedOrderby.filter(
            ([column]) =>
              isPhysicalColumn(column) && sortableSemanticFields.has(column),
          )
        : requestedOrderby;

    let queryObject = {
      ...baseQueryObject,
      columns,
      extras,
      orderby: effectiveOrderby,
      metrics,
      post_processing: postProcessing,
      time_offsets: timeOffsets,
      ...moreProps,
    };

    if (
      formData.server_pagination &&
      options?.extras?.cachedChanges?.[formData.slice_id] &&
      stringifyWithBigInt(
        options?.extras?.cachedChanges?.[formData.slice_id],
      ) !== stringifyWithBigInt(queryObject.filters)
    ) {
      // Reset to the first page: restore the full first-page row_limit rather
      // than carrying over the last page's capped value.
      queryObject = {
        ...queryObject,
        row_offset: 0,
        row_limit: firstPageRowLimit,
      };
      const modifiedOwnState = {
        ...options?.ownState,
        currentPage: 0,
        // Persist the user-selected page size, not the per-request row_limit,
        // which may be capped to the remaining rows on the last page.
        pageSize,
      };
      updateTableOwnState(options?.hooks?.setDataMask, modifiedOwnState);
    }

    // Because we use same buildQuery for all table on the page we need split them by id
    options?.hooks?.setCachedChanges({
      [formData.slice_id]: queryObject.filters,
    });

    if (formData.server_pagination) {
      // Add search filter if search text exists
      if (ownState.searchText && ownState?.searchColumn) {
        queryObject = {
          ...queryObject,
          filters: [
            ...(queryObject.filters || []),
            {
              col: ownState?.searchColumn,
              op: 'ILIKE',
              val: `${ownState.searchText}%`,
            },
          ],
        };
      }
    }

    const extraQueries: QueryObject[] = [];

    const calculationMode = formData.percent_metric_calculation || 'row_limit';

    // The summary row is a display feature: a file download skips its query so a plain
    // export is one file (several queries are bundled into a zip). The all-records query
    // stays: the backend uses it as the denominator for the percent metrics, so skipping it
    // would compute the exported percentages over only the exported rows.
    const isFileExport = ['csv', 'xlsx'].includes(formData.result_format ?? '');

    if (
      calculationMode === 'all_records' &&
      percentMetrics &&
      percentMetrics.length > 0
    ) {
      extraQueries.push({
        ...queryObject,
        columns: [],
        metrics: percentMetrics,
        post_processing: [],
        row_limit: 0,
        row_offset: 0,
        orderby: [],
        is_timeseries: false,
      });
    }

    if (
      metrics?.length &&
      formData.show_totals &&
      !isFileExport &&
      queryMode === QueryMode.Aggregate
    ) {
      const totalsAggregate = toTotalsAggregate(formData.totals_aggregate);
      extraQueries.push({
        ...queryObject,
        columns: [],
        metrics: getTotalsMetrics(metrics, totalsAggregate),
        row_limit: 0,
        row_offset: 0,
        // Reapply only the percent-metric contribution rule so the totals row
        // exposes `%metric` keys (value/value = 100% on the single aggregated
        // row). The time-comparison operator from the main query is omitted on
        // purpose; it must not run against the single-row totals query.
        post_processing: contributionPostProcessing
          ? [contributionPostProcessing]
          : [],
        order_desc: undefined,
        orderby: undefined,
      });
    }

    const interactiveGroupBy = formData.extra_form_data?.interactive_groupby;
    if (interactiveGroupBy && queryObject.columns) {
      queryObject.columns = [
        ...new Set([...queryObject.columns, ...interactiveGroupBy]),
      ];
    }

    // Now since row limit control is always visible even
    // in case of server pagination
    // we must use row limit from form data
    // A file of fewer rows than the chart's limit (the PDF) names the window
    // its "Row limit" percentages are shares of, as a page does.
    const isPaged = formData.server_pagination && !isDownloadQuery;
    const exportWindow = isDownloadQuery
      ? (formData.percent_window_row_limit as number | undefined)
      : undefined;
    if (isPaged || exportWindow !== undefined) {
      // 0 (no row limit) asks for the effective limit, which the server
      // resolves for the window and the page's declared window alike.
      const windowRowLimit = exportWindow ?? (Number(formData?.row_limit) || 0);
      // "Row limit" percentages are shares of the first `row_limit` rows, and
      // this request holds one page of them. Declare that window on the page's
      // contribution rule and ask for its totals, in the slot the all-records
      // query uses in the other mode. The summary row keeps the plain rule.
      const windowContribution: PostProcessingContribution | undefined =
        calculationMode === 'row_limit' && contributionPostProcessing
          ? {
              ...contributionPostProcessing,
              options: {
                ...contributionPostProcessing.options,
                window_row_limit: windowRowLimit,
              },
            }
          : undefined;
      return [
        windowContribution
          ? {
              ...queryObject,
              post_processing: queryObject.post_processing.map(rule =>
                rule === contributionPostProcessing ? windowContribution : rule,
              ),
            }
          : { ...queryObject },
        ...(isPaged
          ? [
              {
                ...queryObject,
                time_offsets: [],
                row_limit: windowRowLimit,
                row_offset: 0,
                post_processing: [],
                is_rowcount: true,
              },
            ]
          : []),
        ...(windowContribution
          ? [
              {
                ...queryObject,
                // The percent metrics are summed; the grouping, filters and
                // ordering stay the page's. On a semantic view the server also
                // selects the page's metrics, which decide its groups.
                metrics: ensureIsArray(percentMetrics),
                // An interactive sort names a metric by its label. The window
                // does not select the display metrics, so an ad hoc metric is
                // ordered by its definition instead.
                orderby: (queryObject.orderby ?? []).map(
                  (orderBy): QueryFormOrderBy => {
                    if (orderBy.length === 0) return orderBy;
                    const [column, ascending] = orderBy;
                    const metric =
                      typeof column === 'string'
                        ? ensureIsArray(queryObject.metrics).find(
                            candidate =>
                              typeof candidate !== 'string' &&
                              getMetricLabel(candidate) === column,
                          )
                        : undefined;
                    return [metric ?? column, ascending];
                  },
                ),
                row_limit: windowRowLimit,
                row_offset: 0,
                post_processing: [],
                is_window_totals: true,
              },
            ]
          : []),
        ...extraQueries,
      ];
    }

    return [queryObject, ...extraQueries];
  });

  // Normalize only rebuilt frontend requests, never saved form data. GET chart
  // data can bypass this builder, so old stored query contexts may still fail
  // strict host validation. Classify each final query, including derived ones.
  if (
    context.datasource.type === DatasourceType.SemanticView &&
    queryMode === QueryMode.Aggregate
  ) {
    context.queries = context.queries.map(query =>
      omitDormantTimeGrain(query, formData.temporal_columns_lookup),
    );
  }
  return context;
};

// Use this closure to cache changing of external filters, if we have server pagination we need reset page to 0, after
// external filter changed
export const cachedBuildQuery = (): BuildQuery<TableChartFormData> => {
  let cachedChanges: any = {};
  const setCachedChanges = (newChanges: any) => {
    cachedChanges = { ...cachedChanges, ...newChanges };
  };

  return (formData, options) => {
    const callerCachedChanges = options?.extras?.cachedChanges;
    return buildQuery(
      { ...formData },
      {
        extras: { cachedChanges: callerCachedChanges ?? cachedChanges },
        ownState: options?.ownState ?? {},
        hooks: {
          ...options?.hooks,
          setDataMask: () => {},
          setCachedChanges: callerCachedChanges ? () => {} : setCachedChanges,
        },
      },
    );
  };
};

export default cachedBuildQuery();

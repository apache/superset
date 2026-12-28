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
import {
  AdhocColumn,
  buildQueryContext,
  ensureIsArray,
  getColumnLabel,
  isPhysicalColumn,
  QueryFormColumn,
  QueryFormOrderBy,
  TimeGranularity,
} from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { Groupby, PivotTableQueryFormData } from '../types';
import { getResultAggregation } from './resultAggregation';
import buildGroupbyCombinations, {
  allMetricsClientAggregatable,
} from './utilities';

// Build the query `columns` for a single rollup level (one prefix of row dims
// crossed with one prefix of column dims), applying temporal BASE_AXIS handling.
function getQueryColumns(
  groupby: Groupby,
  formData: PivotTableQueryFormData,
  timeGrainSqla: TimeGranularity | undefined,
): QueryFormColumn[] {
  // TODO: add deduping of AdhocColumns
  return Array.from(
    new Set([
      ...ensureIsArray<QueryFormColumn>(groupby.rows),
      ...ensureIsArray<QueryFormColumn>(groupby.columns),
    ]),
  ).map(col => {
    if (
      isPhysicalColumn(col) &&
      timeGrainSqla &&
      (formData?.temporal_columns_lookup?.[col] ||
        formData.granularity_sqla === col)
    ) {
      return {
        timeGrain: timeGrainSqla,
        columnType: 'BASE_AXIS',
        sqlExpression: col,
        label: col,
        expressionType: 'SQL',
        ...(formData.datasource?.endsWith('__semantic_view')
          ? { isColumnReference: true }
          : {}),
      } as AdhocColumn;
    }
    return col;
  });
}

export default function buildQuery(formData: PivotTableQueryFormData) {
  const { extra_form_data } = formData;
  const isSemanticView = formData.datasource?.endsWith('__semantic_view');
  const requestedLimit = Number(formData.row_limit);
  const semanticRowLimit =
    Number.isInteger(requestedLimit) && requestedLimit > 0
      ? Math.min(requestedLimit, 10000)
      : 10000;
  const time_grain_sqla =
    extra_form_data?.time_grain_sqla || formData.time_grain_sqla;

  // The full set of dimensions (the leaf level) is always queried; the rollup
  // levels are derived from it. Apply transposePivot here exactly as
  // buildGroupbyCombinations does, so the column order matches the rollup
  // levels. See SIP.md.
  const [fullRows, fullColumnDims] = formData.transposePivot
    ? [formData.groupbyColumns, formData.groupbyRows]
    : [formData.groupbyRows, formData.groupbyColumns];
  const fullGroupby: Groupby = {
    rows: ensureIsArray<QueryFormColumn>(fullRows),
    columns: ensureIsArray<QueryFormColumn>(fullColumnDims),
  };
  const fullColumns = getQueryColumns(fullGroupby, formData, time_grain_sqla);
  // The backend only applies `series_limit` to the columns named in
  // `series_columns`, and silently ignores the limit when there are none. The
  // Series limit control therefore keeps the top N *row* groups, following
  // Transpose pivot like the rest of the chart. Built with the same column
  // handling as `columns` so the labels match. Semantic views hide the control
  // and drop a saved limit (see buildQueryContext), so they are left alone.
  const seriesColumns = isSemanticView
    ? []
    : getQueryColumns(
        { rows: fullGroupby.rows, columns: [] },
        formData,
        time_grain_sqla,
      );

  // A single query always suffices:
  //  - additive metrics (SUM/COUNT/MIN/MAX): a full-detail query whose
  //    subtotals/grand totals transformProps derives by client-side reduction.
  //  - non-additive metrics: a GROUPING SETS query (one `grouping_sets` level
  //    per displayed total/subtotal) so the database computes every level; the
  //    backend falls back to per-level queries on engines without native
  //    support. transformProps splits the combined result by level.
  //  - result aggregation (see resultAggregation.ts): always a full-detail
  //    query, regardless of additivity -- every scope reduces its own
  //    original leaf records client-side, so there is nothing for the
  //    database to roll up in advance.
  const additive = allMetricsClientAggregatable(
    ensureIsArray(formData.metrics),
  );
  const resultAggregation = getResultAggregation(formData.aggregateFunction);
  if (isSemanticView && resultAggregation) {
    throw new Error(
      t(
        'Result aggregation is not supported for Pivot Tables on semantic views. Set Aggregation function to "Use metric definition".',
      ),
    );
  }
  const groupingSets =
    additive || resultAggregation
      ? undefined
      : buildGroupbyCombinations(formData).map(level =>
          // A dimension placed on both axes (a valid, if unusual, config) would
          // otherwise appear twice in the same level, producing a duplicate
          // column in the GROUPING SETS tuple sent to the database.
          Array.from(
            new Set([...level.rows, ...level.columns].map(getColumnLabel)),
          ),
        );

  return buildQueryContext(formData, baseQueryObject => {
    const { series_limit, series_limit_metric, metrics, order_desc } =
      baseQueryObject;
    let orderBy: QueryFormOrderBy[] | undefined;
    if (series_limit_metric) {
      orderBy = [[series_limit_metric, !order_desc]];
    } else if (Array.isArray(metrics) && metrics[0]) {
      orderBy = [[metrics[0], !order_desc]];
    }
    return [
      {
        ...baseQueryObject,
        ...(isSemanticView ? { row_limit: semanticRowLimit } : {}),
        orderby: orderBy,
        columns: fullColumns,
        ...(Number(series_limit) > 0 && seriesColumns.length
          ? { series_columns: seriesColumns }
          : {}),
        ...(groupingSets ? { grouping_sets: groupingSets } : {}),
      },
    ];
  });
}

/*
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
  QueryFormMetric,
  QueryObject,
  TimeGranularity,
} from '@superset-ui/core';
import { ControlPanelsContainerProps } from '@superset-ui/chart-controls';
import buildQuery from '../../src/plugin/buildQuery';
import controlPanel from '../../src/plugin/controlPanel';
import { MetricsLayoutEnum, PivotTableQueryFormData } from '../../src/types';

// buildQuery attaches `grouping_sets` (one entry per rollup level) to the
// query object; it is not part of the base QueryObject type, so narrow to a
// local type instead of casting through `any`. Each level is serialized as
// column *labels* (string[]), matching the backend's `list[list[str]]`
// (see superset/common/query_context_processor.py), not `QueryFormColumn[]`.
type GroupingSetsQuery = QueryObject & { grouping_sets: string[][] };

const formData: PivotTableQueryFormData = {
  groupbyRows: ['row1', 'row2'],
  groupbyColumns: ['col1', 'col2'],
  metrics: ['metric1', 'metric2'],
  tableRenderer: 'Table With Subtotal',
  colOrder: 'key_a_to_z',
  rowOrder: 'key_a_to_z',
  transposePivot: true,
  rowSubtotalPosition: true,
  colSubtotalPosition: true,
  colTotals: true,
  colSubTotals: true,
  rowTotals: true,
  rowSubTotals: true,
  valueFormat: 'SMART_NUMBER',
  datasource: '5__table',
  viz_type: 'my_chart',
  width: 800,
  height: 600,
  combineMetric: false,
  verboseMap: {},
  columnFormats: {},
  currencyFormats: {},
  metricColorFormatters: [],
  dateFormatters: {},
  setDataMask: () => {},
  legacy_order_by: 'count',
  order_desc: true,
  margin: 0,
  time_grain_sqla: TimeGranularity.MONTH,
  temporal_columns_lookup: { col1: true },
  currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
};

test('semantic pivot drops a saved series limit without changing SQL pivots', () => {
  const semanticQuery = buildQuery({
    ...formData,
    datasource: '5__semantic_view',
    series_limit: 2,
  }).queries[0];
  const sqlQuery = buildQuery({ ...formData, series_limit: 2 }).queries[0];

  expect(semanticQuery.series_limit).toBe(0);
  expect(sqlQuery.series_limit).toBe(2);
});

test.each([false, true])(
  'semantic pivot marks a grained date as a column reference (transpose=%s)',
  transposePivot => {
    const semanticQuery = buildQuery({
      ...formData,
      datasource: '5__semantic_view',
      transposePivot,
    }).queries[0];
    const sqlQuery = buildQuery({ ...formData, transposePivot }).queries[0];

    const semanticDate = semanticQuery.columns?.find(
      col => typeof col !== 'string' && col.sqlExpression === 'col1',
    );
    const sqlDate = sqlQuery.columns?.find(
      col => typeof col !== 'string' && col.sqlExpression === 'col1',
    );
    expect(semanticDate).toMatchObject({
      sqlExpression: 'col1',
      timeGrain: TimeGranularity.MONTH,
      isColumnReference: true,
    });
    expect(sqlDate).not.toHaveProperty('isColumnReference');
  },
);

test('semantic pivot bounds its main query while SQL pivot keeps its limit', () => {
  const semanticQuery = buildQuery({
    ...formData,
    datasource: '5__semantic_view',
    row_limit: 0,
  }).queries[0];
  const sqlQuery = buildQuery({ ...formData, row_limit: 0 }).queries[0];

  expect(semanticQuery.row_limit).toBeGreaterThan(0);
  expect(sqlQuery.row_limit).toBe(0);
});

test.each([
  { rowOrder: 'value_z_to_a' },
  { metricsLayout: MetricsLayoutEnum.ROWS },
  { combineMetric: true },
])('semantic pivot preserves rollup layout for %p', override => {
  const semanticQuery = buildQuery({
    ...formData,
    ...override,
    datasource: '5__semantic_view',
  }).queries[0] as GroupingSetsQuery;
  const sqlQuery = buildQuery({ ...formData, ...override })
    .queries[0] as GroupingSetsQuery;

  expect(semanticQuery.row_limit).toBe(10000);
  expect(semanticQuery.grouping_sets).toEqual(sqlQuery.grouping_sets);
  expect(semanticQuery.orderby).toEqual(sqlQuery.orderby);
  if (!override.combineMetric) {
    expect(semanticQuery.grouping_sets).toHaveLength(9);
    expect(semanticQuery.grouping_sets).toContainEqual([]);
  }
});

test.each(['Sum', 'Average'])(
  'semantic pivot refuses %s result aggregation instead of truncating totals',
  aggregateFunction => {
    expect(() =>
      buildQuery({
        ...formData,
        datasource: '5__semantic_view',
        aggregateFunction,
      }),
    ).toThrow('Set Aggregation function to "Use metric definition".');
    expect(() => buildQuery({ ...formData, aggregateFunction })).not.toThrow();
  },
);

test('pivot hides the Series limit control for semantic views', () => {
  const control = controlPanel.controlPanelSections
    .flatMap(section => section?.controlSetRows ?? [])
    .flat()
    .find(
      item =>
        item !== null &&
        typeof item === 'object' &&
        'name' in item &&
        item.name === 'series_limit',
    );
  if (!control || typeof control === 'string' || !('config' in control)) {
    throw new Error('Series limit control is missing');
  }
  if (!control.config.visibility) {
    throw new Error('Series limit visibility is missing');
  }
  const controlProps: ControlPanelsContainerProps = {
    actions: { setDatasource: jest.fn() },
    controls: {},
    exportState: {},
    form_data: formData,
  };
  expect(
    control.config.visibility(
      {
        ...controlProps,
        form_data: { ...formData, datasource: '5__semantic_view' },
      },
      {},
    ),
  ).toBe(false);
  expect(control.config.visibility(controlProps, {})).toBe(true);
});

test('additive metrics use the fast-path: a single full-detail query', () => {
  const { queries } = buildQuery({
    ...formData,
    metrics: [
      {
        expressionType: 'SIMPLE',
        aggregate: 'SUM',
        column: { column_name: 'num' },
        label: 'sum_num',
      },
    ] as QueryFormMetric[],
  });
  expect(queries).toHaveLength(1);
  // The single leaf query carries all dimensions (2 rows + 2 cols).
  expect(queries[0].columns).toHaveLength(4);
});

test('non-additive metrics emit a single GROUPING SETS query with all levels', () => {
  // 2 row dims x 2 col dims -> (2+1) x (2+1) = 9 rollup levels, carried as
  // grouping_sets on a single query (saved-metric strings are non-additive).
  const queryContext = buildQuery(formData);
  expect(queryContext.queries).toHaveLength(1);
  const [query] = queryContext.queries;
  // The single query selects the full set of dimensions ...
  expect(query.columns).toHaveLength(4);
  // ... and requests every rollup level via grouping_sets (grand total = []).
  expect((query as GroupingSetsQuery).grouping_sets).toHaveLength(9);
  expect((query as GroupingSetsQuery).grouping_sets[0]).toEqual([]);
  expect((query as GroupingSetsQuery).grouping_sets[8]).toHaveLength(4);
});

test('should build groupby with series in form data', () => {
  const queryContext = buildQuery(formData);
  // Single GROUPING SETS query: the sole query carries the full column set.
  const query = queryContext.queries[queryContext.queries.length - 1];
  expect(query.columns).toEqual([
    {
      columnType: 'BASE_AXIS',
      expressionType: 'SQL',
      label: 'col1',
      sqlExpression: 'col1',
      timeGrain: 'P1M',
    },
    'col2',
    'row1',
    'row2',
  ]);
});

test('should work with old charts', () => {
  const modifiedFormData = {
    ...formData,
    time_grain_sqla: TimeGranularity.MONTH,
    granularity_sqla: 'col1',
  };
  const queryContext = buildQuery(modifiedFormData);
  // Single GROUPING SETS query: the sole query carries the full column set.
  const query = queryContext.queries[queryContext.queries.length - 1];
  expect(query.columns).toEqual([
    {
      timeGrain: 'P1M',
      columnType: 'BASE_AXIS',
      sqlExpression: 'col1',
      label: 'col1',
      expressionType: 'SQL',
    },
    'col2',
    'row1',
    'row2',
  ]);
});

test('should prefer extra_form_data.time_grain_sqla over formData.time_grain_sqla', () => {
  const modifiedFormData = {
    ...formData,
    extra_form_data: { time_grain_sqla: TimeGranularity.QUARTER },
  };
  const queryContext = buildQuery(modifiedFormData);
  // Single GROUPING SETS query: the sole query carries the full column set.
  const query = queryContext.queries[queryContext.queries.length - 1];
  expect(query.columns?.[0]).toEqual({
    timeGrain: TimeGranularity.QUARTER,
    columnType: 'BASE_AXIS',
    sqlExpression: 'col1',
    label: 'col1',
    expressionType: 'SQL',
  });
});

test('should fallback to formData.time_grain_sqla if extra_form_data.time_grain_sqla is not set', () => {
  const queryContext = buildQuery(formData);
  // Single GROUPING SETS query: the sole query carries the full column set.
  const query = queryContext.queries[queryContext.queries.length - 1];
  expect(query.columns?.[0]).toEqual({
    timeGrain: formData.time_grain_sqla,
    columnType: 'BASE_AXIS',
    sqlExpression: 'col1',
    label: 'col1',
    expressionType: 'SQL',
  });
});

test('should not omit extras.time_grain_sqla from queryContext so dashboards apply them', () => {
  const modifiedFormData = {
    ...formData,
    extra_form_data: { time_grain_sqla: TimeGranularity.QUARTER },
  };
  const queryContext = buildQuery(modifiedFormData);
  // Single GROUPING SETS query: the sole query carries the full column set.
  const query = queryContext.queries[queryContext.queries.length - 1];
  expect(query.extras?.time_grain_sqla).toEqual(TimeGranularity.QUARTER);
});

test.each(['Average', 'Median', 'Count Unique Values'])(
  'result aggregation (%s) queries leaf detail without database rollups',
  aggregateFunction => {
    const queryContext = buildQuery({ ...formData, aggregateFunction });
    const query = queryContext.queries[queryContext.queries.length - 1];
    expect(query).not.toHaveProperty('grouping_sets');
  },
);

test('an unrecognized aggregateFunction value falls back to database rollups', () => {
  // Covers both "Metric" (the control's explicit default) and any other
  // value that isn't one of RESULT_AGGREGATIONS -- e.g. a stale form_data
  // value from a chart saved against an older version of the control.
  const queryContext = buildQuery({
    ...formData,
    aggregateFunction: 'Metric',
  });
  const query = queryContext.queries[queryContext.queries.length - 1];
  expect(query).toHaveProperty('grouping_sets');
});

test('series limit applies to the row dimensions', () => {
  const [query] = buildQuery({
    ...formData,
    transposePivot: false,
    series_limit: 10,
  }).queries;

  expect(query.series_limit).toBe(10);
  expect(query.series_columns).toEqual(['row1', 'row2']);
});

test('series limit follows Transpose pivot and keeps time grain handling', () => {
  const [query] = buildQuery({ ...formData, series_limit: 10 }).queries;

  // transposePivot swaps the axes, so the displayed rows are `groupbyColumns`
  expect(query.series_columns).toEqual([
    {
      columnType: 'BASE_AXIS',
      expressionType: 'SQL',
      label: 'col1',
      sqlExpression: 'col1',
      timeGrain: 'P1M',
    },
    'col2',
  ]);
});

test('no series columns are sent without a series limit', () => {
  const [query] = buildQuery({ ...formData, series_limit: 0 }).queries;

  expect(query.series_columns).toBeUndefined();
});

test('no series columns are sent when there are no row dimensions', () => {
  const [query] = buildQuery({
    ...formData,
    transposePivot: false,
    groupbyRows: [],
    series_limit: 10,
  }).queries;

  expect(query.series_columns).toBeUndefined();
});

test('no series columns are sent for a negative series limit', () => {
  const [query] = buildQuery({ ...formData, series_limit: -5 }).queries;

  expect(query.series_columns).toBeUndefined();
});

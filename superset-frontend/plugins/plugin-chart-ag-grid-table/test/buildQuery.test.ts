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
  QueryMode,
  VizType,
  TimeGranularity,
} from '@superset-ui/core';
import buildQuery, {
  buildQueryUncached,
  cachedBuildQuery,
} from '../src/buildQuery';
import { TableChartFormData } from '../src/types';

const basicFormData: TableChartFormData = {
  viz_type: VizType.Table,
  datasource: '11__table',
  query_mode: QueryMode.Aggregate,
  groupby: ['state'],
  metrics: ['count'],
};

test.each([
  ['json', 2],
  ['csv', 1],
  ['xlsx', 1],
])(
  'show_totals with result_format %s builds %i query(ies)',
  (resultFormat, expectedQueries) => {
    const { queries } = buildQueryUncached({
      ...basicFormData,
      show_totals: true,
      result_format: resultFormat,
    } as TableChartFormData);

    expect(queries).toHaveLength(expectedQueries);
  },
);

test.each([
  ['json', 2],
  ['csv', 1],
  ['xlsx', 1],
])(
  'raw summary with result_format %s builds %i query(ies)',
  (resultFormat, expectedQueries) => {
    const { queries } = buildQueryUncached(
      {
        ...basicFormData,
        query_mode: QueryMode.Raw,
        all_columns: ['state', 'population'],
        show_totals: true,
        result_format: resultFormat,
      } as TableChartFormData,
      { ownState: { rawSummaryColumns: ['population'] } },
    );

    expect(queries).toHaveLength(expectedQueries);
  },
);

// A missing direction takes the control's default, descending, as on the
// server. Saved charts can carry a null, which sorts ascending like false.
test.each([
  { orderDesc: true, expectedAscending: false },
  { orderDesc: false, expectedAscending: true },
  { orderDesc: undefined, expectedAscending: false },
  { orderDesc: null, expectedAscending: true },
])(
  'orders by the sort-by metric in aggregate mode when order_desc is $orderDesc',
  ({ orderDesc, expectedAscending }) => {
    const [query] = buildQueryUncached({
      ...basicFormData,
      metrics: ['count', 'sort_metric'],
      timeseries_limit_metric: 'sort_metric',
      order_desc: orderDesc as boolean | undefined,
    }).queries;
    expect(query.orderby).toEqual([['sort_metric', expectedAscending]]);
  },
);

test('preserves saved semantic pagination offsets and ordering', () => {
  const saved: TableChartFormData = Object.freeze({
    ...basicFormData,
    datasource: '1__semantic_view',
    server_pagination: true,
    server_page_length: 2,
  });
  const ownState = Object.freeze({
    currentPage: 1,
    pageSize: 2,
    sortBy: [{ key: 'state', desc: false }],
  });
  const { queries } = buildQueryUncached(saved, { ownState });
  expect(queries[0]).toMatchObject({
    row_offset: 2,
    row_limit: 2,
    orderby: [['state', true]],
  });
  expect(queries[1]).toMatchObject({ is_rowcount: true, row_offset: 0 });
  expect(saved.server_pagination).toBe(true);
  expect(ownState.currentPage).toBe(1);
});

test('semantic raw table drops ordering for a column no longer selected', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    datasource: '1__semantic_view',
    query_mode: QueryMode.Raw,
    all_columns: ['played_at', 'song_name'],
    order_by_cols: ['["artist_name",false]', '["played_at",false]'],
  }).queries;

  expect(query.columns).toEqual(['played_at', 'song_name']);
  expect(query.orderby).toEqual([['played_at', false]]);
});

test('semantic raw table drops a server-side sort on a column no longer selected', () => {
  const [query] = buildQueryUncached(
    {
      ...basicFormData,
      datasource: '1__semantic_view',
      query_mode: QueryMode.Raw,
      all_columns: ['played_at'],
      server_pagination: true,
      server_page_length: 10,
    },
    { ownState: { sortBy: [{ key: 'artist_name', desc: true }] } },
  ).queries;

  expect(query.orderby).toEqual([]);
});

test('semantic raw table keeps a grid sort on a Dynamic group by column', () => {
  const [query] = buildQueryUncached(
    {
      ...basicFormData,
      datasource: '1__semantic_view',
      query_mode: QueryMode.Raw,
      all_columns: ['played_at'],
      server_pagination: true,
      server_page_length: 10,
      extra_form_data: { interactive_groupby: ['country'] },
    },
    { ownState: { sortBy: [{ key: 'country', desc: true }] } },
  ).queries;

  expect(query.orderby).toEqual([['country', false]]);
});

test('raw table on a dataset keeps an ordering on an unselected column', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    query_mode: QueryMode.Raw,
    all_columns: ['played_at'],
    order_by_cols: ['["artist_name",false]'],
  }).queries;

  expect(query.orderby).toEqual([['artist_name', false]]);
});

const createAdhocColumn = (
  sqlExpression: string,
  label: string,
): AdhocColumn => ({
  sqlExpression,
  label,
  expressionType: 'SQL',
});

test('applies grain to every temporal dimension and keeps the first axis first', () => {
  const grain = 'P1M';
  const [query] = buildQueryUncached({
    ...basicFormData,
    groupby: ['category', 'EndDate', 'StartDate'],
    time_grain_sqla: grain,
    temporal_columns_lookup: { EndDate: true, StartDate: true },
  }).queries;

  expect(query.columns).toEqual([
    {
      timeGrain: grain,
      columnType: 'BASE_AXIS',
      sqlExpression: 'EndDate',
      label: 'EndDate',
      expressionType: 'SQL',
      isColumnReference: true,
    },
    'category',
    {
      timeGrain: grain,
      columnType: 'BASE_AXIS',
      sqlExpression: 'StartDate',
      label: 'StartDate',
      expressionType: 'SQL',
      isColumnReference: true,
    },
  ]);
});

test('marks semantic temporal dimensions as column references', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    datasource: '1__semantic_view',
    groupby: ['StartDate', 'EndDate'],
    time_grain_sqla: 'P1M',
    temporal_columns_lookup: { StartDate: true, EndDate: true },
  }).queries;

  expect(query.columns).toEqual([
    {
      timeGrain: 'P1M',
      columnType: 'BASE_AXIS',
      sqlExpression: 'StartDate',
      label: 'StartDate',
      expressionType: 'SQL',
      isColumnReference: true,
    },
    {
      timeGrain: 'P1M',
      columnType: 'BASE_AXIS',
      sqlExpression: 'EndDate',
      label: 'EndDate',
      expressionType: 'SQL',
      isColumnReference: true,
    },
  ]);
});

test('plugin-chart-ag-grid-table buildQuery - sort mapping for server pagination should map string column colId to backend identifier', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        sortBy: [{ key: 'state', desc: false }],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([['state', true]]);
});

test('plugin-chart-ag-grid-table buildQuery - sort mapping for server pagination should map AdhocColumn colId by sqlExpression', () => {
  const adhocColumn = createAdhocColumn('degree_type', 'Highest Degree');

  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      groupby: [adhocColumn],
    },
    {
      ownState: {
        sortBy: [{ key: 'degree_type', desc: false }],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([['degree_type', true]]);
});

test('plugin-chart-ag-grid-table buildQuery - sort mapping for server pagination should map AdhocColumn colId by label', () => {
  const adhocColumn = createAdhocColumn('degree_type', 'Highest Degree');

  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      groupby: [adhocColumn],
    },
    {
      ownState: {
        sortBy: [{ key: 'Highest Degree', desc: false }],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([['Highest Degree', true]]);
});

test('plugin-chart-ag-grid-table buildQuery - sort mapping for server pagination should map string metric colId to backend identifier', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: ['SUM(revenue)'],
    },
    {
      ownState: {
        sortBy: [{ key: 'SUM(revenue)', desc: true }],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([['SUM(revenue)', false]]);
});

test('plugin-chart-ag-grid-table buildQuery - sort mapping for server pagination should map percent metric with % prefix', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: ['revenue'],
      percent_metrics: ['revenue'],
    },
    {
      ownState: {
        sortBy: [{ key: '%revenue', desc: false }],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([['revenue', true]]);
});

test('plugin-chart-ag-grid-table buildQuery - sort mapping for server pagination should handle desc sort direction correctly', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        sortBy: [{ key: 'state', desc: true }],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([['state', false]]);
});

test('plugin-chart-ag-grid-table buildQuery - CSV export with sortModel should use sortModel for download queries', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      result_format: 'csv',
    },
    {
      ownState: {
        sortModel: [{ colId: 'state', sort: 'asc' }],
        sortBy: [{ key: 'other', desc: false }],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([
    ['state', true],
    ['count', false],
  ]);
});

test('plugin-chart-ag-grid-table buildQuery - CSV export with sortModel should map sortModel with desc direction', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      result_format: 'csv',
    },
    {
      ownState: {
        sortModel: [{ colId: 'state', sort: 'desc' }],
      },
    },
  ).queries;

  expect(query.orderby?.[0]).toEqual(['state', false]);
});

test('plugin-chart-ag-grid-table buildQuery - CSV export with sortModel should handle multi-column sort from sortModel', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      groupby: ['state', 'city'],
      result_format: 'csv',
    },
    {
      ownState: {
        sortModel: [
          { colId: 'state', sort: 'asc', sortIndex: 0 },
          { colId: 'city', sort: 'desc', sortIndex: 1 },
        ],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([
    ['state', true],
    ['city', false],
  ]);
});

test('plugin-chart-ag-grid-table buildQuery - stable sort tie-breaker should add default orderby as tie-breaker for single-column CSV export', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      result_format: 'csv',
      metrics: ['count'],
    },
    {
      ownState: {
        sortModel: [{ colId: 'state', sort: 'asc' }],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([
    ['state', true],
    ['count', false],
  ]);
});

test('plugin-chart-ag-grid-table buildQuery - stable sort tie-breaker should not add tie-breaker if primary sort matches default orderby', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      result_format: 'csv',
      metrics: ['count'],
    },
    {
      ownState: {
        sortModel: [{ colId: 'count', sort: 'desc' }],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([['count', false]]);
});

test('plugin-chart-ag-grid-table buildQuery - stable sort tie-breaker should not add tie-breaker for multi-column sorts', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      groupby: ['state', 'city'],
      result_format: 'csv',
    },
    {
      ownState: {
        sortModel: [
          { colId: 'state', sort: 'asc' },
          { colId: 'city', sort: 'desc' },
        ],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([
    ['state', true],
    ['city', false],
  ]);
});

test('plugin-chart-ag-grid-table buildQuery - stable sort tie-breaker should use label (not sqlExpression) for adhoc column in CSV export sortModel', () => {
  const adhocColumn = createAdhocColumn('sales / 100', 'Margin');

  const [query] = buildQuery(
    {
      ...basicFormData,
      groupby: [adhocColumn],
      result_format: 'csv',
    },
    {
      ownState: {
        sortModel: [{ colId: 'Margin', sort: 'desc' }],
      },
    },
  ).queries;

  expect(query.orderby?.[0]).toEqual(['Margin', false]);
});

test('plugin-chart-ag-grid-table buildQuery - stable sort tie-breaker should not add tie-breaker for non-download queries with server pagination', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        sortBy: [{ key: 'state', desc: false }],
      },
    },
  ).queries;

  expect(query.orderby).toEqual([['state', true]]);
});

test('plugin-chart-ag-grid-table buildQuery - filter handling for CSV export should apply AG Grid filters for download queries', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      result_format: 'csv',
    },
    {
      ownState: {
        filters: [
          {
            col: 'state',
            op: 'IN',
            val: ['CA', 'NY'],
          },
        ],
      },
    },
  ).queries;

  expect(query.filters).toContainEqual({
    col: 'state',
    op: 'IN',
    val: ['CA', 'NY'],
  });
});

test('plugin-chart-ag-grid-table buildQuery - filter handling for CSV export should append AG Grid filters to existing filters', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      result_format: 'csv',
      adhoc_filters: [
        {
          expressionType: 'SIMPLE',
          subject: 'country',
          operator: '==',
          comparator: 'USA',
          clause: 'WHERE',
        },
      ],
    },
    {
      ownState: {
        filters: [
          {
            col: 'state',
            op: 'IN',
            val: ['CA', 'NY'],
          },
        ],
      },
    },
  ).queries;

  expect(query.filters?.length).toBeGreaterThan(1);
  expect(query.filters).toContainEqual({
    col: 'state',
    op: 'IN',
    val: ['CA', 'NY'],
  });
});

test('plugin-chart-ag-grid-table buildQuery - filter handling for CSV export should not apply filters for non-download queries', () => {
  const [query] = buildQuery(basicFormData, {
    ownState: {
      filters: [
        {
          col: 'state',
          op: 'IN',
          val: ['CA', 'NY'],
        },
      ],
    },
  }).queries;

  expect(query.filters).not.toContainEqual({
    col: 'state',
    op: 'IN',
    val: ['CA', 'NY'],
  });
});

test('plugin-chart-ag-grid-table buildQuery - filter handling for CSV export should handle empty filters array', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      result_format: 'csv',
    },
    {
      ownState: {
        filters: [],
      },
    },
  ).queries;

  expect(query.filters).toBeDefined();
});

test('plugin-chart-ag-grid-table buildQuery - column reordering for CSV export should reorder columns based on columnOrder', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      groupby: ['state', 'city', 'country'],
      result_format: 'csv',
    },
    {
      ownState: {
        columnOrder: ['city', 'country', 'state', 'count'],
      },
    },
  ).queries;

  expect(query.columns).toEqual(['city', 'country', 'state']);
});

test('plugin-chart-ag-grid-table buildQuery - column reordering for CSV export should reorder metrics based on columnOrder', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      metrics: ['count', 'revenue', 'profit'],
      result_format: 'csv',
    },
    {
      ownState: {
        columnOrder: ['state', 'profit', 'count', 'revenue'],
      },
    },
  ).queries;

  expect(query.metrics).toEqual(['profit', 'count', 'revenue']);
});

test('plugin-chart-ag-grid-table buildQuery - column reordering for CSV export should preserve unmatched columns at the end', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      groupby: ['state', 'city', 'country'],
      result_format: 'csv',
    },
    {
      ownState: {
        columnOrder: ['city'],
      },
    },
  ).queries;

  expect(query.columns?.[0]).toEqual('city');
  expect(query.columns).toContain('state');
  expect(query.columns).toContain('country');
});

test('plugin-chart-ag-grid-table buildQuery - column reordering for CSV export should match AdhocColumn by sqlExpression in columnOrder', () => {
  const adhocColumn = createAdhocColumn('degree_type', 'Highest Degree');

  const [query] = buildQuery(
    {
      ...basicFormData,
      groupby: ['state', adhocColumn],
      result_format: 'csv',
    },
    {
      ownState: {
        columnOrder: ['degree_type', 'state'],
      },
    },
  ).queries;

  expect(query.columns?.[0]).toMatchObject({
    sqlExpression: 'degree_type',
  });
});

test('plugin-chart-ag-grid-table buildQuery - column reordering for CSV export should not reorder for non-download queries', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      groupby: ['state', 'city'],
    },
    {
      ownState: {
        columnOrder: ['city', 'state'],
      },
    },
  ).queries;

  expect(query.columns).toEqual(['state', 'city']);
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Simple filters should apply agGridSimpleFilters to query.filters', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridSimpleFilters: [
          { col: 'state', op: '==', val: 'CA' },
          { col: 'city', op: 'ILIKE', val: '%San%' },
        ],
      },
    },
  ).queries;

  expect(query.filters).toContainEqual({
    col: 'state',
    op: '==',
    val: 'CA',
  });
  expect(query.filters).toContainEqual({
    col: 'city',
    op: 'ILIKE',
    val: '%San%',
  });
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Simple filters should append simple filters to existing filters', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      adhoc_filters: [
        {
          expressionType: 'SIMPLE',
          subject: 'country',
          operator: '==',
          comparator: 'USA',
          clause: 'WHERE',
        },
      ],
    },
    {
      ownState: {
        agGridSimpleFilters: [{ col: 'state', op: '==', val: 'CA' }],
      },
    },
  ).queries;

  expect(query.filters?.length).toBeGreaterThan(1);
  expect(query.filters).toContainEqual({
    col: 'state',
    op: '==',
    val: 'CA',
  });
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Simple filters should handle empty agGridSimpleFilters array', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridSimpleFilters: [],
      },
    },
  ).queries;

  expect(query.filters).toBeDefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Simple filters should not apply simple filters when server pagination is disabled', () => {
  const [query] = buildQuery(basicFormData, {
    ownState: {
      agGridSimpleFilters: [{ col: 'state', op: '==', val: 'CA' }],
    },
  }).queries;

  expect(query.filters).not.toContainEqual({
    col: 'state',
    op: '==',
    val: 'CA',
  });
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Complex WHERE clause should apply agGridComplexWhere to query.extras.where', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridComplexWhere: '(age > 18 AND age < 65)',
      },
    },
  ).queries;

  expect(query.extras?.where).toBe('(age > 18 AND age < 65)');
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Complex WHERE clause should combine with existing WHERE clause using AND', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      adhoc_filters: [
        {
          expressionType: 'SQL',
          clause: 'WHERE',
          sqlExpression: 'country = "USA"',
        },
      ],
    },
    {
      ownState: {
        agGridComplexWhere: '(age > 18 AND age < 65)',
      },
    },
  ).queries;

  expect(query.extras?.where).toContain('country = "USA"');
  expect(query.extras?.where).toContain('(age > 18 AND age < 65)');
  expect(query.extras?.where).toContain(' AND ');
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Complex WHERE clause should handle empty agGridComplexWhere', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridComplexWhere: '',
      },
    },
  ).queries;

  // Empty string should not set extras.where (undefined or empty string both acceptable)
  expect(query.extras?.where || undefined).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Complex WHERE clause should not apply WHERE clause when server pagination is disabled', () => {
  const [query] = buildQuery(basicFormData, {
    ownState: {
      agGridComplexWhere: '(age > 18)',
    },
  }).queries;

  // When server_pagination is disabled, AG Grid filters should not be applied
  expect(query.extras?.where || undefined).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters HAVING clause should apply agGridHavingClause to query.extras.having', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: ['SUM(revenue)'],
    },
    {
      ownState: {
        agGridHavingClause: 'SUM(revenue) > 1000',
      },
    },
  ).queries;

  expect(query.extras?.having).toBe('SUM(revenue) > 1000');
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters HAVING clause should combine with existing HAVING clause using AND', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: ['SUM(revenue)', 'COUNT(*)'],
      adhoc_filters: [
        {
          expressionType: 'SQL',
          clause: 'HAVING',
          sqlExpression: 'COUNT(*) > 10',
        },
      ],
    },
    {
      ownState: {
        agGridHavingClause: 'SUM(revenue) > 1000',
      },
    },
  ).queries;

  expect(query.extras?.having).toContain('COUNT(*) > 10');
  expect(query.extras?.having).toContain('SUM(revenue) > 1000');
  expect(query.extras?.having).toContain(' AND ');
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters HAVING clause should handle metric filters correctly', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: ['AVG(score)', 'MAX(points)'],
    },
    {
      ownState: {
        agGridHavingClause: '(AVG(score) >= 90 AND MAX(points) < 100)',
      },
    },
  ).queries;

  expect(query.extras?.having).toBe('(AVG(score) >= 90 AND MAX(points) < 100)');
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters HAVING clause should not apply HAVING clause when server pagination is disabled', () => {
  const [query] = buildQuery(basicFormData, {
    ownState: {
      agGridHavingClause: 'SUM(revenue) > 1000',
    },
  }).queries;

  // When server_pagination is disabled, AG Grid filters should not be applied
  expect(query.extras?.having || undefined).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should exclude AG Grid WHERE filters from totals query', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      show_totals: true,
      query_mode: QueryMode.Aggregate,
    },
    {
      ownState: {
        agGridComplexWhere: 'age > 18',
      },
    },
  );

  const [mainQuery] = queries;
  const [, , totalsQuery] = queries; // queries[1] is rowcount, queries[2] is totals

  expect(mainQuery.extras?.where).toBe('age > 18');
  expect(totalsQuery.extras?.where).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should preserve non-AG Grid WHERE clauses in totals', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      show_totals: true,
      query_mode: QueryMode.Aggregate,
      adhoc_filters: [
        {
          expressionType: 'SQL',
          clause: 'WHERE',
          sqlExpression: 'country = "USA"',
        },
      ],
    },
    {
      ownState: {
        agGridComplexWhere: 'age > 18',
      },
    },
  );

  const [mainQuery] = queries;
  const [, , totalsQuery] = queries; // queries[1] is rowcount, queries[2] is totals

  expect(mainQuery.extras?.where).toContain('country = "USA"');
  expect(mainQuery.extras?.where).toContain('age > 18');
  expect(totalsQuery.extras?.where).toContain('country = "USA"');
  expect(totalsQuery.extras?.where).not.toContain('age > 18');
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should handle totals when AG Grid WHERE is only clause', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      show_totals: true,
      query_mode: QueryMode.Aggregate,
    },
    {
      ownState: {
        agGridComplexWhere: 'status = "active"',
      },
    },
  );

  const [, , totalsQuery] = queries; // queries[1] is rowcount, queries[2] is totals

  expect(totalsQuery.extras?.where).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should handle totals with empty WHERE clause after removal', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      show_totals: true,
      query_mode: QueryMode.Aggregate,
      adhoc_filters: [
        {
          expressionType: 'SQL',
          clause: 'WHERE',
          sqlExpression: 'country = "USA"',
        },
      ],
    },
    {
      ownState: {
        agGridComplexWhere: 'country = "USA"',
      },
    },
  );

  const [, , totalsQuery] = queries; // queries[1] is rowcount, queries[2] is totals

  // After removing AG Grid WHERE, totals should still have the adhoc filter
  expect(totalsQuery.extras).toBeDefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should exclude AG Grid HAVING filters from totals query', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      show_totals: true,
      query_mode: QueryMode.Aggregate,
    },
    {
      ownState: {
        agGridHavingClause: 'count > 10',
      },
    },
  );

  const [mainQuery] = queries;
  const [, , totalsQuery] = queries; // queries[1] is rowcount, queries[2] is totals

  expect(mainQuery.extras?.having).toBe('count > 10');
  expect(totalsQuery.extras?.having).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should exclude download HAVING filters from totals query', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      show_totals: true,
      query_mode: QueryMode.Aggregate,
      result_format: 'json',
      result_type: 'results',
      server_pagination: true,
    },
    {
      ownState: {
        agGridFilterModel: {
          count: {
            filterType: 'number',
            type: 'greaterThan',
            filter: 10,
          },
        },
      },
    },
  );

  const [mainQuery] = queries;
  const [, totalsQuery] = queries;

  expect(mainQuery.extras?.having).toBe('count > 10');
  expect(totalsQuery.extras?.having).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling sends filtered download column filters as structured, dialect-safe filters', () => {
  // Regression test for the ClickHouse "Invalid SQL clause" export bug:
  // header filters on column names containing spaces must NOT be
  // interpolated unquoted into extras.where (which fails backend clause
  // validation on ClickHouse and any dialect that needs identifier
  // quoting). Structured { col, op, val } filters let the backend quote
  // each identifier for the target dialect, so the same fix works for
  // ClickHouse, Postgres, MySQL and BigQuery.
  const { queries } = buildQuery(
    {
      ...basicFormData,
      query_mode: QueryMode.Raw,
      all_columns: ['Destination Address Street', 'Destination Address State'],
      result_format: 'csv',
    },
    {
      ownState: {
        agGridFilterModel: {
          'Destination Address Street': {
            filterType: 'text',
            type: 'contains',
            filter: 'Main',
          },
          'Destination Address State': {
            filterType: 'set',
            values: ['CA', 'NY'],
          },
        },
      },
    },
  );

  const [query] = queries;
  expect(query.filters).toEqual(
    expect.arrayContaining([
      { col: 'Destination Address Street', op: 'ILIKE', val: '%Main%' },
      { col: 'Destination Address State', op: 'IN', val: ['CA', 'NY'] },
    ]),
  );
  // The regressed path put these on extras.where as raw, unquoted SQL;
  // the structured path leaves the WHERE clause empty.
  expect(query.extras?.where || undefined).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling sends an equals download filter with the == FilterOperator (not raw =)', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      query_mode: QueryMode.Raw,
      all_columns: ['Destination Address State'],
      result_format: 'csv',
    },
    {
      ownState: {
        agGridFilterModel: {
          'Destination Address State': {
            filterType: 'text',
            type: 'equals',
            filter: 'CA',
          },
        },
      },
    },
  );

  const [query] = queries;
  expect(query.filters).toContainEqual({
    col: 'Destination Address State',
    op: '==',
    val: 'CA',
  });
  expect(query.extras?.where || undefined).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling splits a numeric inRange download filter into two bounded filters', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      query_mode: QueryMode.Raw,
      all_columns: ['Age'],
      result_format: 'csv',
    },
    {
      ownState: {
        agGridFilterModel: {
          Age: {
            filterType: 'number',
            type: 'inRange',
            filter: 18,
            filterTo: 65,
          },
        },
      },
    },
  );

  const [query] = queries;
  expect(query.filters).toEqual(
    expect.arrayContaining([
      { col: 'Age', op: '>=', val: 18 },
      { col: 'Age', op: '<=', val: 65 },
    ]),
  );
  expect(query.extras?.where || undefined).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should exclude a non-metric download WHERE filter from the totals query', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      show_totals: true,
      query_mode: QueryMode.Aggregate,
      result_format: 'json',
      result_type: 'results',
      server_pagination: true,
    },
    {
      ownState: {
        agGridFilterModel: {
          state: { filterType: 'text', type: 'equals', filter: 'CA' },
        },
      },
    },
  );

  const [mainQuery] = queries;
  const [, totalsQuery] = queries;
  const stateFilter = { col: 'state', op: '==', val: 'CA' };

  expect(mainQuery.filters).toContainEqual(stateFilter);
  expect(totalsQuery.filters ?? []).not.toContainEqual(stateFilter);
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling routes a percent-metric download filter (keyed %label) to HAVING, not WHERE', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      metrics: ['count'],
      percent_metrics: ['count'],
      query_mode: QueryMode.Aggregate,
      result_format: 'csv',
    },
    {
      ownState: {
        agGridFilterModel: {
          '%count': {
            filterType: 'number',
            type: 'greaterThan',
            filter: 0.5,
          },
        },
      },
    },
  );

  const [query] = queries;
  expect(query.extras?.having).toContain('%count');
  expect(query.filters ?? []).not.toContainEqual(
    expect.objectContaining({ col: '%count' }),
  );
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling routes a "% <metric>" time comparison download filter to HAVING, not a structured WHERE filter', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      query_mode: QueryMode.Aggregate,
      result_format: 'csv',
    },
    {
      ownState: {
        agGridFilterModel: {
          '% count': {
            filterType: 'number',
            type: 'greaterThan',
            filter: 5,
          },
        },
      },
    },
  );

  const [query] = queries;
  // Time-comparison columns are keyed "% <label>" (a space after %). They
  // must not become a structured WHERE filter -- the backend can't resolve
  // that column and would silently drop the filter, returning unfiltered
  // rows. Keep them on the raw HAVING path so an unresolvable filter fails
  // loudly instead.
  expect(query.filters ?? []).not.toContainEqual(
    expect.objectContaining({ col: '% count' }),
  );
  expect(query.extras?.having).toContain('% count');
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should not modify totals query when no AG Grid filters applied', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      show_totals: true,
      query_mode: QueryMode.Aggregate,
    },
    {
      ownState: {},
    },
  );

  const [, , totalsQuery] = queries; // queries[1] is rowcount, queries[2] is totals

  expect(totalsQuery.columns).toEqual([]);
  expect(totalsQuery.row_limit).toBe(0);
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling all_records percent-metric denominator reflects AG Grid filters but totals do not', () => {
  // Regression test: the all_records denominator query is built from
  // the post-filter queryObject (so it matches the main query's result
  // set), while the totals query intentionally strips AG Grid
  // WHERE/HAVING so it summarizes the unfiltered chart-level data.
  const { queries } = buildQuery(
    {
      ...basicFormData,
      metrics: ['count'],
      percent_metrics: ['count'],
      percent_metric_calculation: 'all_records',
      show_totals: true,
      server_pagination: true,
      query_mode: QueryMode.Aggregate,
    },
    {
      ownState: {
        agGridComplexWhere: 'age > 18',
      },
    },
  );

  // [main, rowcount, all_records denominator, totals]
  const [, , allRecordsQuery] = queries;
  const [, , , totalsQuery] = queries;

  expect(allRecordsQuery.extras?.where).toBe('age > 18');
  expect(allRecordsQuery.columns).toEqual([]);
  expect(allRecordsQuery.metrics).toEqual(['count']);
  expect(allRecordsQuery.row_limit).toBe(0);
  expect(allRecordsQuery.row_offset).toBe(0);
  expect(allRecordsQuery.orderby).toEqual([]);
  expect(allRecordsQuery.is_timeseries).toBe(false);

  expect(totalsQuery.extras?.where).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should reapply percent-metric contribution op to totals query', () => {
  // Regression test for #37627: when a percent metric is configured and
  // Show Summary (show_totals) is enabled, the totals query must rename
  // percent-metric columns (`metric` -> `%metric`) so the footer can
  // look them up. Otherwise the totals row renders 0.000%.
  const { queries } = buildQuery({
    ...basicFormData,
    metrics: ['count'],
    percent_metrics: ['count'],
    show_totals: true,
    query_mode: QueryMode.Aggregate,
  });

  // No server pagination -> queries[1] is the totals query.
  const [, totalsQuery] = queries;
  const contributionRule = {
    operation: 'contribution',
    options: {
      columns: ['count'],
      rename_columns: ['%count'],
    },
  };

  expect(queries[0].post_processing).toContainEqual(contributionRule);
  expect(totalsQuery.post_processing).toEqual([contributionRule]);
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should omit time-comparison op from totals post_processing', () => {
  // The totals query must reuse ONLY the contribution rule; the
  // time-comparison operator from the main query must not run against
  // the single-row totals query.
  const { queries } = buildQuery({
    ...basicFormData,
    metrics: ['count'],
    percent_metrics: ['count'],
    show_totals: true,
    query_mode: QueryMode.Aggregate,
    time_compare: ['1 year ago'],
    comparison_type: 'values',
  });

  const [, totalsQuery] = queries;

  // Exactly one op (contribution) — the time-comparison operator from the
  // main query must not be carried over to the single-row totals query.
  expect(totalsQuery.post_processing).toHaveLength(1);
  expect(totalsQuery.post_processing?.[0]).toMatchObject({
    operation: 'contribution',
  });
  // The reused rule matches the main query's contribution rule verbatim.
  expect(totalsQuery.post_processing?.[0]).toEqual(
    queries[0].post_processing?.find(op => op?.operation === 'contribution'),
  );
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Totals query handling should leave totals post_processing empty without percent metrics', () => {
  const { queries } = buildQuery({
    ...basicFormData,
    metrics: ['count'],
    show_totals: true,
    query_mode: QueryMode.Aggregate,
  });

  const [, totalsQuery] = queries;
  expect(totalsQuery.post_processing).toEqual([]);
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Integration - all filter types together should apply simple, WHERE, and HAVING filters simultaneously', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: ['SUM(revenue)', 'COUNT(*)'],
    },
    {
      ownState: {
        agGridSimpleFilters: [{ col: 'state', op: '==', val: 'CA' }],
        agGridComplexWhere: '(age > 18 AND age < 65)',
        agGridHavingClause: 'SUM(revenue) > 1000',
      },
    },
  ).queries;

  expect(query.filters).toContainEqual({
    col: 'state',
    op: '==',
    val: 'CA',
  });
  expect(query.extras?.where).toBe('(age > 18 AND age < 65)');
  expect(query.extras?.having).toBe('SUM(revenue) > 1000');
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Integration - all filter types together should combine AG Grid filters with adhoc filters', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      adhoc_filters: [
        {
          expressionType: 'SIMPLE',
          subject: 'country',
          operator: '==',
          comparator: 'USA',
          clause: 'WHERE',
        },
        {
          expressionType: 'SQL',
          clause: 'WHERE',
          sqlExpression: 'region = "West"',
        },
      ],
    },
    {
      ownState: {
        agGridSimpleFilters: [
          { col: 'state', op: 'IN', val: ['CA', 'OR', 'WA'] },
        ],
        agGridComplexWhere: "status = 'active'",
      },
    },
  ).queries;

  expect(query.filters).toContainEqual({
    col: 'state',
    op: 'IN',
    val: ['CA', 'OR', 'WA'],
  });
  expect(query.extras?.where).toContain('region = "West"');
  expect(query.extras?.where).toContain("status = 'active'");
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Integration - all filter types together should reset currentPage to 0 when filtering', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        currentPage: 5,
        agGridSimpleFilters: [{ col: 'state', op: '==', val: 'CA' }],
      },
    },
  ).queries;

  // The query itself doesn't have page info, but ownState should be updated
  expect(query.filters).toContainEqual({
    col: 'state',
    op: '==',
    val: 'CA',
  });
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Integration - all filter types together should include filter metadata in ownState', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridFilterModel: {
          state: { filterType: 'text', type: 'equals', filter: 'CA' },
        },
        lastFilteredColumn: 'state',
        lastFilteredInputPosition: 'first',
      },
    },
  ).queries;

  // Query should be generated with the filter model metadata
  expect(query).toBeDefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Integration - all filter types together should handle complex real-world scenario', () => {
  const { queries } = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      show_totals: true,
      query_mode: QueryMode.Aggregate,
      groupby: ['state', 'city'],
      metrics: ['SUM(revenue)', 'AVG(score)', 'COUNT(*)'],
      adhoc_filters: [
        {
          expressionType: 'SIMPLE',
          subject: 'country',
          operator: '==',
          comparator: 'USA',
          clause: 'WHERE',
        },
      ],
    },
    {
      ownState: {
        agGridSimpleFilters: [
          { col: 'state', op: 'IN', val: ['CA', 'NY', 'TX'] },
        ],
        agGridComplexWhere: '(population > 100000 AND growth_rate > 0.05)',
        agGridHavingClause: '(SUM(revenue) > 1000000 AND AVG(score) >= 4.5)',
        currentPage: 0,
        pageSize: 50,
      },
    },
  );

  const [mainQuery] = queries;
  const [, , totalsQuery] = queries; // queries[1] is rowcount, queries[2] is totals

  // Main query should have all filters
  expect(mainQuery.filters).toContainEqual({
    col: 'state',
    op: 'IN',
    val: ['CA', 'NY', 'TX'],
  });
  expect(mainQuery.extras?.where).toContain('population > 100000');
  expect(mainQuery.extras?.having).toContain('SUM(revenue) > 1000000');

  // Totals query should exclude AG Grid WHERE (since it's the only WHERE clause, it should be undefined)
  expect(totalsQuery.extras?.where).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Edge cases should handle null ownState gracefully', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {},
  ).queries;

  expect(query).toBeDefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Edge cases should handle ownState without filter properties', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        currentPage: 0,
        pageSize: 20,
      },
    },
  ).queries;

  expect(query).toBeDefined();
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Edge cases should handle filters with special SQL characters', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridSimpleFilters: [{ col: 'name', op: '==', val: "O'Brien" }],
      },
    },
  ).queries;

  expect(query.filters).toContainEqual({
    col: 'name',
    op: '==',
    val: "O'Brien",
  });
});

test('plugin-chart-ag-grid-table buildQuery - AG Grid server-side filters Edge cases should handle very long filter clauses', () => {
  const longWhereClause = Array(50)
    .fill(0)
    .map((_, i) => `field${i} > ${i}`)
    .join(' AND ');

  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridComplexWhere: longWhereClause,
      },
    },
  ).queries;

  expect(query.extras?.where).toBe(longWhereClause);
});

test('plugin-chart-ag-grid-table buildQuery - metrics handling in different query modes should not include metrics in raw records mode', () => {
  const [query] = buildQuery({
    viz_type: VizType.Table,
    datasource: '11__table',
    query_mode: QueryMode.Raw,
    all_columns: ['state', 'city'],
  }).queries;

  expect(query.metrics).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - metrics handling in different query modes should set metrics to empty array in aggregate mode when no metrics specified', () => {
  const [query] = buildQuery({
    viz_type: VizType.Table,
    datasource: '11__table',
    query_mode: QueryMode.Aggregate,
    groupby: ['state'],
  }).queries;

  expect(query.metrics).toEqual([]);
});

test('plugin-chart-ag-grid-table buildQuery - aggregate mode should keep an explicit orderby over the metric default', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    orderby: [['state', true]],
  }).queries;

  expect(query.orderby).toEqual([['state', true]]);
});

test('plugin-chart-ag-grid-table buildQuery - aggregate mode should default to the first metric when only raw-mode order_by_cols is set', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    order_by_cols: ['["state", true]'],
  }).queries;

  expect(query.orderby).toEqual([['count', false]]);
});

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should resolve inline SQL metric labels in WHERE clause', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: [
        {
          expressionType: 'SQL',
          sqlExpression: 'SUM(revenue)',
          label: 'Total Revenue',
        },
      ],
    },
    {
      ownState: {
        agGridComplexWhere: 'Total Revenue > 1000',
      },
    },
  ).queries;

  expect(query.extras?.where).toBe('(SUM(revenue)) > 1000');
});

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should resolve SIMPLE metric labels in HAVING clause', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: [
        {
          expressionType: 'SIMPLE',
          aggregate: 'SUM',
          column: { column_name: 'revenue' },
          label: 'Total Revenue',
        },
      ],
    },
    {
      ownState: {
        agGridHavingClause: 'Total Revenue > 1000',
      },
    },
  ).queries;

  expect(query.extras?.having).toBe('(SUM(revenue)) > 1000');
});

test.each([
  ['where', 'agGridComplexWhere'],
  ['having', 'agGridHavingClause'],
] as const)(
  'plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should resolve a label in %s only once when the own state is used again',
  (clause, ownStateKey) => {
    const ownState = {
      [ownStateKey]: 'revenue > 1000',
      metricSqlExpressions: { revenue: 'SUM(revenue)' },
    };
    const build = (currentPage: number) =>
      buildQuery(
        { ...basicFormData, server_pagination: true },
        { ownState: Object.assign(ownState, { currentPage }) },
      ).queries[0].extras?.[clause];

    expect(build(0)).toBe('(SUM(revenue)) > 1000');
    expect(build(1)).toBe('(SUM(revenue)) > 1000');
    expect(ownState[ownStateKey]).toBe('revenue > 1000');
  },
);

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should resolve adhoc column SQL expressions in WHERE clause', () => {
  const adhocColumn = createAdhocColumn('UPPER(city)', 'City Upper');

  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      groupby: [adhocColumn],
    },
    {
      ownState: {
        agGridComplexWhere: "City Upper = 'NEW YORK'",
      },
    },
  ).queries;

  expect(query.extras?.where).toContain('UPPER(city)');
});

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should wrap CASE expressions in parentheses', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridComplexWhere: "degree_level = 'High'",
        metricSqlExpressions: {
          degree_level: "CASE WHEN degree = 'PhD' THEN 'High' ELSE 'Low' END",
        },
      },
    },
  ).queries;

  expect(query.extras?.where).toBe(
    "(CASE WHEN degree = 'PhD' THEN 'High' ELSE 'Low' END) = 'High'",
  );
});

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should wrap aggregate expressions in parentheses', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridHavingClause: 'total_count > 100',
        metricSqlExpressions: {
          total_count: 'COUNT(*)',
        },
      },
    },
  ).queries;

  expect(query.extras?.having).toBe('(COUNT(*)) > 100');
});

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should quote simple column names without parentheses', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridComplexWhere: "status = 'active'",
        metricSqlExpressions: {
          status: 'user_status',
        },
      },
    },
  ).queries;

  expect(query.extras?.where).toBe("user_status = 'active'");
});

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should resolve longer labels before shorter ones', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: [
        {
          expressionType: 'SQL',
          sqlExpression: 'COUNT(*)',
          label: 'count',
        },
        {
          expressionType: 'SQL',
          sqlExpression: 'COUNT(DISTINCT id)',
          label: 'count_distinct',
        },
      ],
    },
    {
      ownState: {
        agGridHavingClause: 'count_distinct > 5 AND count > 10',
      },
    },
  ).queries;

  expect(query.extras?.having).toContain('(COUNT(DISTINCT id)) > 5');
  expect(query.extras?.having).toContain('(COUNT(*)) > 10');
});

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should prefer query-level expressions over datasource-level', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: [
        {
          expressionType: 'SQL',
          sqlExpression: 'SUM(amount)',
          label: 'total',
        },
      ],
    },
    {
      ownState: {
        agGridHavingClause: 'total > 500',
        metricSqlExpressions: {
          total: 'SUM(old_amount)',
        },
      },
    },
  ).queries;

  // Query-level SUM(amount) should win over datasource-level SUM(old_amount)
  expect(query.extras?.having).toBe('(SUM(amount)) > 500');
});

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should not modify clause when no labels match', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
    },
    {
      ownState: {
        agGridComplexWhere: 'physical_column > 10',
      },
    },
  ).queries;

  expect(query.extras?.where).toBe('physical_column > 10');
});

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should resolve labels in both WHERE and HAVING simultaneously', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: true,
      metrics: [
        {
          expressionType: 'SQL',
          sqlExpression: 'SUM(sales)',
          label: 'Total Sales',
        },
      ],
    },
    {
      ownState: {
        agGridComplexWhere: "region = 'West'",
        agGridHavingClause: 'Total Sales > 1000',
        metricSqlExpressions: {
          region: "CASE WHEN area = 'W' THEN 'West' ELSE 'East' END",
        },
      },
    },
  ).queries;

  expect(query.extras?.where).toContain('CASE WHEN');
  expect(query.extras?.having).toBe('(SUM(sales)) > 1000');
});

test('plugin-chart-ag-grid-table buildQuery - label-to-SQL resolution in WHERE/HAVING should not resolve labels when server pagination is disabled', () => {
  const [query] = buildQuery(
    {
      ...basicFormData,
      server_pagination: false,
      metrics: [
        {
          expressionType: 'SQL',
          sqlExpression: 'SUM(revenue)',
          label: 'Total Revenue',
        },
      ],
    },
    {
      ownState: {
        agGridComplexWhere: 'Total Revenue > 1000',
        metricSqlExpressions: {
          some_col: 'COUNT(*)',
        },
      },
    },
  ).queries;

  expect(query.extras?.where || undefined).toBeUndefined();
});

const rawFormData: TableChartFormData = {
  viz_type: VizType.Table,
  datasource: '11__table',
  query_mode: QueryMode.Raw,
  all_columns: ['name', 'num'],
  show_totals: true,
};

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals drops summary columns missing from the raw selection', () => {
  // Own state can outlive a datasource or column-selection change; a
  // persisted name absent from all_columns must never reach a SUM metric.
  const { queries } = buildQuery(rawFormData, {
    ownState: { rawSummaryColumns: ['num', 'ghost_col'] },
  });

  expect(queries).toHaveLength(2);
  expect(queries[1].metrics).toEqual([
    {
      expressionType: 'SIMPLE',
      aggregate: 'SUM',
      column: { column_name: 'num' },
      label: 'num',
    },
  ]);
});

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals keeps calculated dataset columns in the totals metrics', () => {
  // Calculated columns are dataset-backed and resolve server-side from
  // the column name alone (standard SIMPLE adhoc-metric resolution); the
  // selection intersection must not assume physical columns only.
  const { queries } = buildQuery(
    { ...rawFormData, all_columns: ['name', 'num', 'boys_ratio_calc'] },
    { ownState: { rawSummaryColumns: ['num', 'boys_ratio_calc'] } },
  );

  expect(queries).toHaveLength(2);
  expect(queries[1].metrics).toEqual([
    {
      expressionType: 'SIMPLE',
      aggregate: 'SUM',
      column: { column_name: 'num' },
      label: 'num',
    },
    {
      expressionType: 'SIMPLE',
      aggregate: 'SUM',
      column: { column_name: 'boys_ratio_calc' },
      label: 'boys_ratio_calc',
    },
  ]);
});

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals adds no totals query when every primed column left the selection', () => {
  const { queries } = buildQuery(rawFormData, {
    ownState: { rawSummaryColumns: ['ghost_col'] },
  });

  expect(queries).toHaveLength(1);
});

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals adds a SUM totals query when summary columns are primed', () => {
  const { queries } = buildQuery(rawFormData, {
    ownState: { rawSummaryColumns: ['num'] },
  });

  expect(queries).toHaveLength(2);
  expect(queries[1]).toEqual(
    expect.objectContaining({
      columns: [],
      row_limit: 0,
      row_offset: 0,
      metrics: [
        {
          expressionType: 'SIMPLE',
          aggregate: 'SUM',
          column: { column_name: 'num' },
          label: 'num',
        },
      ],
    }),
  );
  expect(queries[1].orderby).toBeUndefined();
});

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals adds no totals query without primed summary columns', () => {
  const { queries } = buildQuery(rawFormData, { ownState: {} });
  expect(queries).toHaveLength(1);
});

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals adds no totals query when show_totals is off', () => {
  const { queries } = buildQuery(
    { ...rawFormData, show_totals: false },
    { ownState: { rawSummaryColumns: ['num'] } },
  );
  expect(queries).toHaveLength(1);
});

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals keeps the totals query last with server pagination', () => {
  const { queries } = buildQuery(
    { ...rawFormData, server_pagination: true },
    { ownState: { rawSummaryColumns: ['num'] } },
  );

  expect(queries).toHaveLength(3);
  expect(queries[1].is_rowcount).toBe(true);
  expect(queries[2].columns).toEqual([]);
  expect(queries[2].row_limit).toBe(0);
});

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals keeps aggregate-mode totals metrics untouched', () => {
  const { queries } = buildQuery(
    {
      viz_type: VizType.Table,
      datasource: '11__table',
      query_mode: QueryMode.Aggregate,
      groupby: ['state'],
      metrics: ['count'],
      show_totals: true,
    },
    { ownState: {} },
  );

  expect(queries).toHaveLength(2);
  expect(queries[1].columns).toEqual([]);
  expect(queries[1].metrics).toEqual(['count']);
});

test("plugin-chart-ag-grid-table buildQuery - raw records summary totals defaults aggregate-mode totals to the metric's own aggregate", () => {
  const simpleMetric = {
    expressionType: 'SIMPLE' as const,
    column: { column_name: 'sales' },
    aggregate: 'SUM' as const,
    label: 'sum_sales',
  };
  const { queries } = buildQuery(
    {
      viz_type: VizType.Table,
      datasource: '11__table',
      query_mode: QueryMode.Aggregate,
      groupby: ['state'],
      metrics: [simpleMetric],
      show_totals: true,
    },
    { ownState: {} },
  );

  expect(queries[1].metrics).toEqual([simpleMetric]);
});

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals keeps COUNT_DISTINCT in aggregate-mode totals by default', () => {
  const countDistinctMetric = {
    expressionType: 'SIMPLE' as const,
    column: { column_name: 'contract_id' },
    aggregate: 'COUNT_DISTINCT' as const,
    label: 'contracts',
  };
  const { queries } = buildQuery(
    {
      viz_type: VizType.Table,
      datasource: '11__table',
      query_mode: QueryMode.Aggregate,
      groupby: ['state'],
      metrics: [countDistinctMetric],
      show_totals: true,
    },
    { ownState: {} },
  );

  expect(queries[1].metrics).toEqual([countDistinctMetric]);
});

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals overrides aggregate-mode totals to AVG for a simple metric when totals_aggregate is set', () => {
  const simpleMetric = {
    expressionType: 'SIMPLE' as const,
    column: { column_name: 'sales' },
    aggregate: 'SUM' as const,
    label: 'sum_sales',
  };
  const { queries } = buildQuery(
    {
      viz_type: VizType.Table,
      datasource: '11__table',
      query_mode: QueryMode.Aggregate,
      groupby: ['state'],
      metrics: [simpleMetric],
      show_totals: true,
      totals_aggregate: 'AVG',
    },
    { ownState: {} },
  );

  // Main query keeps the metric's own aggregation.
  expect(queries[0].metrics).toEqual([simpleMetric]);
  // Summary query uses the chosen totals aggregate instead.
  expect(queries[1].metrics).toEqual([{ ...simpleMetric, aggregate: 'AVG' }]);
});

test('plugin-chart-ag-grid-table buildQuery - raw records summary totals applies totals_aggregate to raw-mode summary columns', () => {
  const { queries } = buildQuery(
    { ...rawFormData, totals_aggregate: 'AVG' },
    { ownState: { rawSummaryColumns: ['num'] } },
  );

  expect(queries[1].metrics).toEqual([
    {
      expressionType: 'SIMPLE',
      aggregate: 'AVG',
      column: { column_name: 'num' },
      label: 'num',
    },
  ]);
});

const serverPaginationFormData: TableChartFormData = {
  ...basicFormData,
  server_pagination: true,
};

test('plugin-chart-ag-grid-table buildQuery - server pagination row limit uses user row limit when it is lower than server page size', () => {
  const { queries } = buildQuery(
    {
      ...serverPaginationFormData,
      row_limit: 10,
      server_page_length: 20,
      slice_id: 101,
    },
    {
      ownState: {
        currentPage: 0,
        pageSize: 20,
      },
    },
  );

  expect(queries[0]).toMatchObject({
    row_limit: 10,
    row_offset: 0,
  });
});

test('plugin-chart-ag-grid-table buildQuery - server pagination row limit limits server page size by remaining rows inside user row limit', () => {
  const { queries } = buildQuery(
    {
      ...serverPaginationFormData,
      row_limit: 120,
      server_page_length: 50,
      slice_id: 102,
    },
    {
      ownState: {
        currentPage: 2,
        pageSize: 50,
      },
    },
  );

  expect(queries[0]).toMatchObject({
    row_limit: 20,
    row_offset: 100,
  });
});

test('plugin-chart-ag-grid-table buildQuery - server pagination row limit clamps pages beyond the row limit instead of emitting row_limit: 0', () => {
  const { queries } = buildQuery(
    {
      ...serverPaginationFormData,
      row_limit: 120,
      server_page_length: 50,
      slice_id: 103,
    },
    {
      ownState: {
        // Page 5 is well past the cap; offset would be 250 > 120, which
        // previously made row_limit collapse to 0 ("no limit").
        currentPage: 5,
        pageSize: 50,
      },
    },
  );

  expect(queries[0].row_limit).not.toBe(0);
  expect(queries[0]).toMatchObject({
    row_limit: 20,
    row_offset: 100,
  });
});

test('plugin-chart-ag-grid-table buildQuery - server pagination row limit restores the full first-page row limit after a filter change reset', () => {
  // Uncached export lets us seed cachedChanges directly.
  const { queries } = buildQueryUncached(
    {
      ...serverPaginationFormData,
      row_limit: 120,
      server_page_length: 50,
      slice_id: 104,
    },
    {
      // User was on the capped last page (row_limit would be 20)...
      ownState: {
        currentPage: 2,
        pageSize: 50,
      },
      // ...then an external filter changed, so the cached filters differ
      // from the current ones and pagination resets to page 0.
      extras: {
        cachedChanges: {
          104: [{ col: 'state', op: '==', val: 'previous' }],
        },
      },
    },
  );

  expect(queries[0].row_limit).not.toBe(0);
  expect(queries[0]).toMatchObject({
    row_limit: 50,
    row_offset: 0,
  });
});

test('plugin-chart-ag-grid-table buildQuery - server pagination row limit compares BigInt filter values without throwing', () => {
  // Integers outside the safe range arrive as native BigInt values
  // (json-bigint), e.g. from a cross filter on a large ID column.
  const { queries } = buildQueryUncached(
    {
      ...serverPaginationFormData,
      slice_id: 108,
      extra_form_data: {
        filters: [{ col: 'id', op: 'IN', val: [BigInt('9007199254740993')] }],
      },
    },
    {
      ownState: { currentPage: 2, pageSize: 50 },
      extras: {
        cachedChanges: {
          108: [{ col: 'id', op: 'IN', val: [BigInt('9007199254740995')] }],
        },
      },
      hooks: { setDataMask: jest.fn(), setCachedChanges: jest.fn() },
    },
  );

  expect(queries[0]).toMatchObject({ row_offset: 0 });
});

test('plugin-chart-ag-grid-table buildQuery - server pagination row limit keeps the full export row limit on a download after a filter change', () => {
  // A CSV/JSON export uses the same buildQuery, so a filter-reset caused
  // by stale cachedChanges must not shrink the export to the page size.
  const { queries } = buildQueryUncached(
    {
      ...serverPaginationFormData,
      row_limit: 120,
      server_page_length: 50,
      result_format: 'csv',
      slice_id: 107,
    },
    {
      ownState: {
        currentPage: 2,
        pageSize: 50,
      },
      extras: {
        cachedChanges: {
          107: [{ col: 'state', op: '==', val: 'previous' }],
        },
      },
    },
  );

  expect(queries[0]).toMatchObject({
    row_limit: 120,
    row_offset: 0,
  });
});

test('plugin-chart-ag-grid-table buildQuery - server pagination row limit persists the user page size, not the capped limit, on filter reset', () => {
  const setDataMask = jest.fn();
  buildQueryUncached(
    {
      ...serverPaginationFormData,
      row_limit: 120,
      server_page_length: 50,
      slice_id: 106,
    },
    {
      // On the capped last page, the per-request row_limit is 20.
      ownState: {
        currentPage: 2,
        pageSize: 50,
      },
      extras: {
        cachedChanges: {
          106: [{ col: 'state', op: '==', val: 'previous' }],
        },
      },
      hooks: { setDataMask, setCachedChanges: jest.fn() },
    },
  );

  // The persisted page size must stay 50, not collapse to the capped 20.
  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      ownState: expect.objectContaining({
        currentPage: 0,
        pageSize: 50,
      }),
    }),
  );
});

test('plugin-chart-ag-grid-table buildQuery - server pagination row limit applies the configured row limit when pagination is disabled via page size 0', () => {
  // server_page_length: 0 means "no pagination"; the request must still
  // honor the configured row limit instead of emitting row_limit: 0,
  // which the backend treats as "no limit".
  const { queries } = buildQuery(
    {
      ...serverPaginationFormData,
      row_limit: 1000,
      server_page_length: 0,
      slice_id: 108,
    },
    {
      ownState: {
        currentPage: 0,
        pageSize: 0,
      },
    },
  );

  expect(queries[0]).toMatchObject({
    row_limit: 1000,
    row_offset: 0,
  });
});

test('plugin-chart-ag-grid-table buildQuery - server pagination row limit restores the configured row limit on filter reset when pagination is disabled', () => {
  const { queries } = buildQueryUncached(
    {
      ...serverPaginationFormData,
      row_limit: 1000,
      server_page_length: 0,
      slice_id: 109,
    },
    {
      ownState: {
        currentPage: 0,
        pageSize: 0,
      },
      extras: {
        cachedChanges: {
          109: [{ col: 'state', op: '==', val: 'previous' }],
        },
      },
    },
  );

  expect(queries[0]).toMatchObject({
    row_limit: 1000,
    row_offset: 0,
  });
});

test('plugin-chart-ag-grid-table buildQuery - server pagination row limit falls back to the page size when no row limit is configured', () => {
  const { queries } = buildQuery(
    {
      ...serverPaginationFormData,
      row_limit: undefined,
      server_page_length: 50,
      slice_id: 105,
    },
    {
      ownState: {
        currentPage: 3,
        pageSize: 50,
      },
    },
  );

  expect(queries[0]).toMatchObject({
    row_limit: 50,
    row_offset: 150,
  });
});

const pagedFormData = (value: string): TableChartFormData => ({
  ...basicFormData,
  query_mode: QueryMode.Aggregate,
  groupby: ['state'],
  metrics: ['count'],
  server_pagination: true,
  server_page_length: 10,
  row_limit: 100,
  slice_id: 201,
  adhoc_filters: [
    {
      expressionType: 'SIMPLE',
      subject: 'state',
      operator: '==',
      comparator: value,
      clause: 'WHERE',
    },
  ],
});

const thirdPage = { ownState: { currentPage: 2, pageSize: 10 } };

test('cachedBuildQuery uses a caller page reset cache and leaves its own alone', () => {
  const build = cachedBuildQuery();
  const hooks = { setDataMask: jest.fn(), setCachedChanges: jest.fn() };

  expect(build(pagedFormData('a'), thirdPage).queries[0].row_offset).toBe(20);

  const withCallerCache = build(pagedFormData('b'), {
    ...thirdPage,
    extras: { cachedChanges: {} },
    hooks,
  });
  expect(withCallerCache.queries[0].row_offset).toBe(20);
  expect(hooks.setDataMask).not.toHaveBeenCalled();
  expect(hooks.setCachedChanges).not.toHaveBeenCalled();

  expect(build(pagedFormData('b'), thirdPage).queries[0].row_offset).toBe(0);
});

test('cachedBuildQuery resets from a caller cache without calling the caller setDataMask', () => {
  const setDataMask = jest.fn();
  const { queries } = cachedBuildQuery()(pagedFormData('b'), {
    ...thirdPage,
    extras: {
      cachedChanges: { 201: [{ col: 'state', op: '==', val: 'a' }] },
    },
    hooks: { setDataMask, setCachedChanges: jest.fn() },
  });

  expect(queries[0].row_offset).toBe(0);
  expect(setDataMask).not.toHaveBeenCalled();
});

test.each(['json', 'csv'])(
  'omits a dormant semantic grain from non-temporal %s requests',
  result_format => {
    const form: TableChartFormData = {
      ...basicFormData,
      datasource: '7__semantic_view',
      viz_type: VizType.TableAgGrid,
      time_grain_sqla: TimeGranularity.DAY,
      temporal_columns_lookup: { state: false },
      server_pagination: true,
      server_page_length: 10,
      show_totals: true,
      result_format,
    };
    const original = structuredClone(form);
    const { queries } = buildQueryUncached(form);
    expect(queries).toHaveLength(result_format === 'csv' ? 1 : 3);
    queries.forEach(query => {
      expect(query.extras).not.toHaveProperty('time_grain_sqla');
    });
    expect(form).toEqual(original);
  },
);

test.each<Partial<TableChartFormData>>([
  { temporal_columns_lookup: undefined },
  { temporal_columns_lookup: { state: true } },
  { granularity_sqla: 'created_at' },
  {
    groupby: [
      {
        expressionType: 'SQL',
        sqlExpression: 'year(created_at)',
        label: 'year',
      },
    ],
  },
  { extra_form_data: { interactive_groupby: ['unknown'] } },
  { datasource: '11__table' },
  { query_mode: QueryMode.Raw, all_columns: ['state'] },
])(
  'retains active, unknown or out-of-scope Interactive Table grains: %j',
  overrides => {
    const [query] = buildQueryUncached({
      ...basicFormData,
      datasource: '7__semantic_view',
      time_grain_sqla: TimeGranularity.DAY,
      temporal_columns_lookup: { state: false },
      ...overrides,
    }).queries;
    expect(query.extras?.time_grain_sqla).toBe(TimeGranularity.DAY);
  },
);

test.each(['7__semantic_view', '11__table'])(
  'marks the grained temporal column as a column reference: %s',
  datasource => {
    const [axis, ...rest] =
      buildQueryUncached({
        ...basicFormData,
        datasource,
        groupby: ['order_date', 'state'],
        time_grain_sqla: TimeGranularity.MONTH,
        temporal_columns_lookup: { order_date: true, state: false },
      }).queries[0].columns ?? [];
    expect(axis).toMatchObject({
      columnType: 'BASE_AXIS',
      sqlExpression: 'order_date',
      timeGrain: TimeGranularity.MONTH,
    });
    expect((axis as AdhocColumn).isColumnReference).toBe(true);
    expect(rest).toEqual(['state']);
  },
);

const pagedPercentFormData = {
  query_mode: QueryMode.Aggregate,
  groupby: ['state'],
  metrics: ['count'],
  percent_metrics: ['sum__num'],
  show_totals: true,
  server_pagination: true,
  server_page_length: 10,
  row_limit: 100,
};

test('paged row-limit percentages request the totals of the row-limit window', () => {
  const { queries } = buildQueryUncached(
    { ...basicFormData, ...pagedPercentFormData } as TableChartFormData,
    {
      ownState: {
        currentPage: 2,
        pageSize: 10,
        searchText: 'C',
        searchColumn: 'state',
      },
    },
  );

  // [page, row count, window totals, summary row]
  expect(queries).toHaveLength(4);
  const [page, rowcount, window, summary] = queries;
  expect(page).toMatchObject({ row_offset: 20, row_limit: 10 });
  expect(page.post_processing?.[0]).toMatchObject({
    operation: 'contribution',
    options: { window_row_limit: 100 },
  });
  expect(rowcount.is_rowcount).toBe(true);
  expect(window).toMatchObject({
    is_window_totals: true,
    row_limit: 100,
    row_offset: 0,
    post_processing: [],
  });
  // The window is the rows being paged through: same grouping, filters
  // (including the search) and ordering as the page.
  expect(window.columns).toEqual(page.columns);
  expect(window.filters).toEqual(page.filters);
  expect(window.orderby).toEqual(page.orderby);
  // Only the percent metrics are summed.
  expect(window.metrics).toEqual(['sum__num']);
  // The summary row keeps its own denominator.
  expect(summary.post_processing?.[0]).toMatchObject({
    operation: 'contribution',
  });
  expect(
    (summary.post_processing?.[0] as { options?: object })?.options,
  ).not.toHaveProperty('window_row_limit');
});

test.each([
  ['unpaged', { server_pagination: false }],
  ['all records', { percent_metric_calculation: 'all_records' }],
  ['csv download', { result_format: 'csv' }],
  ['no percent metrics', { percent_metrics: [] }],
])('%s requests no window totals', (_name, overrides) => {
  const { queries } = buildQueryUncached({
    ...basicFormData,
    ...pagedPercentFormData,
    ...overrides,
  } as TableChartFormData);

  expect(queries.some(query => query.is_window_totals)).toBe(false);
  queries.forEach(query =>
    (query.post_processing ?? []).forEach(rule =>
      expect(
        (rule as { options?: object } | undefined)?.options ?? {},
      ).not.toHaveProperty('window_row_limit'),
    ),
  );
});

test.each([
  ['a row limit of 0', { row_limit: 0 }],
  ['no row limit', { row_limit: undefined }],
])(
  'with %s, the page still declares the window the server resolves',
  (_name, overrides) => {
    const { queries } = buildQueryUncached({
      ...basicFormData,
      ...pagedPercentFormData,
      ...overrides,
    } as TableChartFormData);

    // [page, row count, window totals, summary row]
    expect(queries).toHaveLength(4);
    const [page, , window] = queries;
    // 0 asks for the effective row limit; the server resolves it and sets
    // the page's window to match, so shares are never of the page alone.
    expect(page.post_processing?.[0]).toMatchObject({
      operation: 'contribution',
      options: { window_row_limit: 0 },
    });
    expect(window).toMatchObject({ is_window_totals: true, row_limit: 0 });
  },
);

test('the window orders by an ad hoc display metric through its definition', () => {
  const displayCount = {
    expressionType: 'SQL' as const,
    sqlExpression: 'COUNT(*)',
    label: 'Display Count',
  };
  const { queries } = buildQueryUncached(
    {
      ...basicFormData,
      ...pagedPercentFormData,
      metrics: [displayCount],
    } as TableChartFormData,
    {
      ownState: {
        currentPage: 0,
        pageSize: 10,
        sortBy: [{ key: 'Display Count', desc: true }],
      },
    },
  );

  const window = queries.find(query => query.is_window_totals);
  expect(queries[0].orderby).toEqual([['Display Count', false]]);
  // The window selects only the percent metric, so the sort carries the
  // display metric's definition rather than a label it cannot resolve.
  expect(window?.metrics).toEqual(['sum__num']);
  expect(window?.orderby).toEqual([[displayCount, false]]);
});

test('an aggregate query on a semantic view keeps its metric ordering', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    datasource: '1__semantic_view',
  }).queries;

  expect(query.orderby).toEqual([['count', false]]);
});

test('a grid sort on a removed column falls back to the Ordering of a raw semantic view', () => {
  const [query] = buildQueryUncached(
    {
      ...basicFormData,
      datasource: '1__semantic_view',
      query_mode: QueryMode.Raw,
      all_columns: ['played_at', 'song_name'],
      order_by_cols: ['["artist_name",false]', '["played_at",false]'],
      server_pagination: true,
      server_page_length: 10,
    },
    { ownState: { sortBy: [{ key: 'artist_name', desc: true }] } },
  ).queries;

  expect(query.orderby).toEqual([['played_at', false]]);
});

test('inferred raw mode that still queries metrics keeps the metric ordering of a semantic view', () => {
  const [query] = buildQueryUncached({
    viz_type: VizType.TableAgGrid,
    datasource: '1__semantic_view',
    all_columns: ['state'],
    metrics: ['count'],
    order_by_cols: ['["count",false]'],
  } as TableChartFormData).queries;

  expect(query.metrics).toEqual(['count']);
  expect(query.orderby).toEqual([['count', false]]);
});

test.each(['values', 'difference'])(
  'requests time comparison on a chart with only percent metrics (comparison type %s)',
  comparisonType => {
    const [query] = buildQueryUncached({
      ...basicFormData,
      query_mode: QueryMode.Aggregate,
      groupby: ['category'],
      metrics: [],
      percent_metrics: ['count'],
      time_compare: ['1 year ago'],
      comparison_type: comparisonType,
      time_range: '2020-01-01 : 2021-01-01',
    }).queries;

    expect(query.time_offsets).toEqual(['1 year ago']);
    expect(query.metrics).toEqual(['count']);
    expect(query.post_processing).toContainEqual({
      operation: 'contribution',
      options: {
        columns: ['count', 'count__1 year ago'],
        rename_columns: ['%count', '%count__1 year ago'],
      },
    });
    // Only regular metrics go through the compare operator, so there is
    // nothing for it to compare here.
    expect(
      query.post_processing?.some(rule => rule?.operation === 'compare'),
    ).toBe(false);
  },
);

test('leaves time comparison off in raw mode, where percent metrics are not queried', () => {
  // A raw-mode chart can keep percent metrics saved from aggregate mode.
  const [query] = buildQueryUncached({
    ...basicFormData,
    query_mode: QueryMode.Raw,
    all_columns: ['category'],
    metrics: [],
    percent_metrics: ['count'],
    time_compare: ['1 year ago'],
    comparison_type: 'values',
    time_range: '2020-01-01 : 2021-01-01',
  }).queries;

  expect(query.time_offsets).toEqual([]);
});

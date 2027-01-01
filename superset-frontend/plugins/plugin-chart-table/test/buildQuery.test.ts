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
  TimeGranularity,
  VizType,
} from '@superset-ui/core';
import buildQueryCached, {
  buildQuery as buildQueryUncached,
  cachedBuildQuery,
} from '../src/buildQuery';
import { TableChartFormData } from '../src/types';

const basicFormData: TableChartFormData = {
  viz_type: VizType.Table,
  datasource: '11__table',
};

test('semantic Table uses the dashboard duration on both slots', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    datasource: '1__semantic_view',
    groupby: ['day'],
    temporal_columns_lookup: { day: true },
    metrics: ['sales'],
    time_grain_sqla: TimeGranularity.DAY,
    extra_form_data: { time_grain_sqla: TimeGranularity.MONTH },
  }).queries;
  expect(query.columns?.[0]).toMatchObject({ timeGrain: 'P1M' });
  expect(query.extras?.time_grain_sqla).toBe('P1M');
});

test('a semantic dashboard override does not add a calendar map to SQL', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    groupby: ['day'],
    metrics: ['sales'],
    extra_form_data: { dimension_grains: { day: 'calendar:sunday' } },
  }).queries;
  expect(query.extras).not.toHaveProperty('dimension_grains');
});

test('only grouped table queries carry field grain selections', () => {
  const dimension_grains = { day: 'calendar:sunday' };
  const { queries } = buildQueryUncached({
    ...basicFormData,
    datasource: '1__semantic_view',
    groupby: ['day'],
    metrics: ['sales'],
    percent_metrics: ['sales'],
    dimension_grains,
    server_pagination: true,
    show_totals: true,
    percent_metric_calculation: 'all_records',
  });
  expect(queries.map(q => q.extras?.dimension_grains)).toEqual([
    dimension_grains,
    dimension_grains,
    undefined,
    undefined,
  ]);
  expect(queries[0].extras?.dimension_grains).not.toBe(
    queries[1].extras?.dimension_grains,
  );
});

test('omits dormant grain only for known non-temporal selected columns', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    datasource: '2__semantic_view',
    metrics: ['orders'],
    groupby: ['country'],
    temporal_columns_lookup: { country: false },
    time_grain_sqla: TimeGranularity.DAY,
  }).queries;
  expect(query.columns).toEqual(['country']);
  expect(query.extras).not.toHaveProperty('time_grain_sqla');
});

test.each<Partial<TableChartFormData>>([
  { groupby: ['unknown'], temporal_columns_lookup: {} },
  { groupby: ['unknown'] },
  {
    groupby: ['country', 'unknown'],
    temporal_columns_lookup: { country: false },
  },
  {
    groupby: [
      { expressionType: 'SQL', sqlExpression: 'year(ds)', label: 'year' },
    ],
  },
  { granularity_sqla: 'metric_time' },
  {
    groupby: ['metric_time', 'other_time'],
    temporal_columns_lookup: { metric_time: true, other_time: true },
  },
  {
    extra_form_data: { interactive_groupby: ['metric_time'] },
    temporal_columns_lookup: { metric_time: true },
  },
  { datasource: '11__table' },
  { query_mode: QueryMode.Raw },
])(
  'preserves grain for active, ambiguous or out-of-scope input %j',
  overrides => {
    const [query] = buildQueryUncached({
      ...basicFormData,
      datasource: '2__semantic_view',
      metrics: ['orders'],
      groupby: [],
      time_grain_sqla: TimeGranularity.DAY,
      ...overrides,
    }).queries;
    expect(query.extras?.time_grain_sqla).toBe(TimeGranularity.DAY);
  },
);

test.each([
  undefined,
  null,
  '',
  'invalid',
  'P2D',
  'date',
  'P1W/1970-01-04T00:00:00Z',
])('does not normalize unrecognized or absent grain %s', grain => {
  const form = {
    ...basicFormData,
    datasource: '2__semantic_view',
    metrics: ['orders'],
    groupby: [],
    time_grain_sqla: grain,
  } as unknown as TableChartFormData;
  expect(buildQueryUncached(form).queries[0].extras?.time_grain_sqla).toBe(
    grain,
  );
});

test.each([
  TimeGranularity.DAY,
  TimeGranularity.MONTH,
  TimeGranularity.HOUR,
  TimeGranularity.SIX_HOURS,
])('omits dormant semantic grain %s without changing the saved form', grain => {
  const form: TableChartFormData = {
    ...basicFormData,
    datasource: '2__semantic_view',
    metrics: ['count_lifetime_orders'],
    groupby: [],
    time_grain_sqla: grain,
    time_range: '2026-01-01 : 2026-02-01',
    row_limit: 123,
  };
  const original = structuredClone(form);
  Object.freeze(form.groupby);
  Object.freeze(form.metrics);
  Object.freeze(form);
  const result = buildQueryUncached(form);

  expect(result.queries[0].extras).not.toHaveProperty('time_grain_sqla');
  expect(result.queries[0]).toMatchObject({
    columns: [],
    metrics: ['count_lifetime_orders'],
    time_range: form.time_range,
    row_limit: 123,
  });
  expect(form).toEqual(original);
  expect(result.form_data).toEqual(original);
});

test('normalizes final dormant override in all semantic derived queries', () => {
  const form: TableChartFormData = {
    ...basicFormData,
    datasource: '2__semantic_view',
    groupby: [],
    metrics: ['orders'],
    percent_metrics: ['orders'],
    percent_metric_calculation: 'all_records',
    show_totals: true,
    server_pagination: true,
    server_page_length: 10,
    row_limit: 50,
    time_grain_sqla: TimeGranularity.DAY,
    extra_form_data: Object.freeze({ time_grain_sqla: TimeGranularity.MONTH }),
  };
  const original = structuredClone(form);
  Object.freeze(form);
  const { queries } = buildQueryUncached(form);

  expect(queries).toHaveLength(4);
  queries.forEach(query => {
    expect(query.extras).not.toHaveProperty('time_grain_sqla');
  });
  expect(queries[1].is_rowcount).toBe(true);
  expect(form).toEqual(original);
});

test('normalizes totals independently of the active semantic main axis', () => {
  const { queries } = buildQueryUncached({
    ...basicFormData,
    datasource: '2__semantic_view',
    metrics: ['orders'],
    groupby: ['metric_time'],
    temporal_columns_lookup: { metric_time: true },
    time_grain_sqla: TimeGranularity.MONTH,
    show_totals: true,
  });

  expect(queries[0].extras?.time_grain_sqla).toBe(TimeGranularity.MONTH);
  expect(queries[1].columns).toEqual([]);
  expect(queries[1].extras).not.toHaveProperty('time_grain_sqla');
});

test('keeps the selected semantic grain through axis removal and re-addition', () => {
  const form: TableChartFormData = {
    ...basicFormData,
    datasource: '2__semantic_view',
    metrics: ['orders'],
    groupby: ['metric_time'],
    temporal_columns_lookup: { metric_time: true },
    time_grain_sqla: TimeGranularity.MONTH,
  };
  expect(buildQueryUncached(form).queries[0].extras?.time_grain_sqla).toBe(
    TimeGranularity.MONTH,
  );
  expect(
    buildQueryUncached({ ...form, groupby: [] }).queries[0].extras,
  ).not.toHaveProperty('time_grain_sqla');
  expect(buildQueryUncached(form).queries[0].extras?.time_grain_sqla).toBe(
    TimeGranularity.MONTH,
  );
  expect(form.time_grain_sqla).toBe(TimeGranularity.MONTH);
});

test.each([
  ['json', 2],
  ['csv', 1],
  ['xlsx', 1],
])(
  'show_totals with result_format %s builds %i query(ies), so a download is one file',
  (resultFormat, expectedQueries) => {
    const { queries } = buildQueryUncached({
      ...basicFormData,
      groupby: ['col1'],
      metrics: ['aaa'],
      query_mode: QueryMode.Aggregate,
      show_totals: true,
      result_format: resultFormat,
    } as TableChartFormData);

    expect(queries).toHaveLength(expectedQueries);
  },
);

test.each([
  ['json', 2],
  ['csv', 2],
  ['xlsx', 2],
])(
  'percent_metric_calculation all_records with result_format %s builds %i queries, keeping the percent denominator for a download',
  (resultFormat, expectedQueries) => {
    const { queries } = buildQueryUncached({
      ...basicFormData,
      groupby: ['col1'],
      metrics: ['aaa'],
      percent_metrics: ['aaa'],
      percent_metric_calculation: 'all_records',
      query_mode: QueryMode.Aggregate,
      result_format: resultFormat,
    } as TableChartFormData);

    expect(queries).toHaveLength(expectedQueries);
  },
);

const extraQueryFormData: TableChartFormData = {
  ...basicFormData,
  time_grain_sqla: TimeGranularity.MONTH,
  groupby: ['col1'],
  query_mode: QueryMode.Aggregate,
  show_totals: true,
  metrics: ['aaa', 'aaa'],
  adhoc_filters: [
    {
      expressionType: 'SQL',
      sqlExpression: "status IN ('In Process')",
      clause: 'WHERE',
      subject: null,
      operator: null,
      comparator: null,
      isExtra: false,
      isNew: false,
      datasourceWarning: false,
      filterOptionName: 'filter_v8m9t9oq5re_ndzk6g5am7',
    } as any,
  ],
};
test.each([TimeGranularity.DAY, TimeGranularity.MONTH])(
  'preserves semantic temporal references with grain %s',
  grain => {
    const [query] = buildQueryUncached({
      ...basicFormData,
      datasource: '2__semantic_view',
      metrics: ['average_order_value'],
      groupby: ['metric_time'],
      time_grain_sqla: grain,
      temporal_columns_lookup: { metric_time: true },
    }).queries;

    expect(query.columns).toEqual([
      {
        timeGrain: grain,
        columnType: 'BASE_AXIS',
        sqlExpression: 'metric_time',
        label: 'metric_time',
        expressionType: 'SQL',
        isColumnReference: true,
      },
    ]);
    expect(query.metrics).toEqual(['average_order_value']);
  },
);

test('preserves semantic reference when a filter overrides the chart grain', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    datasource: '2__semantic_view',
    groupby: ['metric_time'],
    time_grain_sqla: TimeGranularity.DAY,
    extra_form_data: { time_grain_sqla: TimeGranularity.MONTH },
    temporal_columns_lookup: { metric_time: true },
  }).queries;

  expect(query.columns).toEqual([
    {
      timeGrain: TimeGranularity.MONTH,
      columnType: 'BASE_AXIS',
      sqlExpression: 'metric_time',
      label: 'metric_time',
      expressionType: 'SQL',
      isColumnReference: true,
    },
  ]);
});

test('applies grain to every temporal dimension and keeps the first axis first', () => {
  const grain = TimeGranularity.MONTH;
  const customColumn: AdhocColumn = {
    expressionType: 'SQL',
    sqlExpression: 'year(created_at)',
    label: 'created_year',
  };
  const [query] = buildQueryUncached({
    ...basicFormData,
    groupby: ['category', customColumn, 'EndDate', 'StartDate'],
    metrics: ['count'],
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
    customColumn,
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

test('applies dashboard grain override to every temporal dimension', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    groupby: ['StartDate', 'EndDate'],
    metrics: ['count'],
    time_grain_sqla: TimeGranularity.DAY,
    extra_form_data: { time_grain_sqla: TimeGranularity.MONTH },
    temporal_columns_lookup: { StartDate: true, EndDate: true },
  }).queries;

  expect(query.columns).toEqual([
    {
      timeGrain: TimeGranularity.MONTH,
      columnType: 'BASE_AXIS',
      sqlExpression: 'StartDate',
      label: 'StartDate',
      expressionType: 'SQL',
      isColumnReference: true,
    },
    {
      timeGrain: TimeGranularity.MONTH,
      columnType: 'BASE_AXIS',
      sqlExpression: 'EndDate',
      label: 'EndDate',
      expressionType: 'SQL',
      isColumnReference: true,
    },
  ]);
});

test.each(['2__semantic_view', '11__table'])(
  'retains raw temporal columns without a grain for %s',
  datasource => {
    const [query] = buildQueryUncached({
      ...basicFormData,
      datasource,
      groupby: ['metric_time'],
      temporal_columns_lookup: { metric_time: true },
    }).queries;

    expect(query.columns).toEqual(['metric_time']);
  },
);

test('semantic raw table drops ordering for a column no longer selected', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    datasource: '2__semantic_view',
    query_mode: QueryMode.Raw,
    all_columns: ['played_at', 'song_name'],
    order_by_cols: ['["artist_name",false]', '["played_at",false]'],
  }).queries;

  expect(query.columns).toEqual(['played_at', 'song_name']);
  expect(query.orderby).toEqual([['played_at', false]]);
});

test.each([
  { percentMetrics: [], label: 'groupby only' },
  { percentMetrics: ['count'], label: 'percent metric only' },
])(
  'semantic aggregate clears raw ordering with $label',
  ({ percentMetrics }) => {
    const [query] = buildQueryUncached({
      ...basicFormData,
      datasource: '2__semantic_view',
      query_mode: QueryMode.Aggregate,
      groupby: ['song_name'],
      metrics: [],
      percent_metrics: percentMetrics,
      all_columns: ['played_at'],
      order_by_cols: ['["played_at",false]'],
    }).queries;

    expect(query.columns).toEqual(['song_name']);
    expect(query.orderby).toEqual([]);
  },
);

test.each([
  { key: 'song_name', metrics: [], label: 'groupby column' },
  { key: 'count', metrics: ['count'], label: 'metric' },
])(
  'semantic aggregate retains valid paginated $label ordering',
  ({ key, metrics }) => {
    const [query] = buildQueryUncached(
      {
        ...basicFormData,
        datasource: '2__semantic_view',
        query_mode: QueryMode.Aggregate,
        groupby: ['song_name'],
        metrics,
        server_pagination: true,
      },
      { ownState: { sortBy: [{ key, desc: true }] } },
    ).queries;

    expect(query.orderby).toEqual([[key, false]]);
  },
);

test.each([
  ['a column', 'category', ['category', true]],
  ['a dynamic group by column', 'region', ['region', true]],
  ['a percent metric', '%count', ['count', true]],
  ['a metric with % in its label', '%margin', ['%margin', true]],
  ['a column the chart no longer has', 'removed', ['count', false]],
])('sorts by %s with server pagination', (_, key, expected) => {
  const [query] = buildQueryUncached(
    {
      ...basicFormData,
      query_mode: QueryMode.Aggregate,
      groupby: ['category'],
      metrics: [
        'count',
        'margin',
        {
          expressionType: 'SQL',
          sqlExpression: 'AVG(margin)',
          label: '%margin',
        },
      ],
      percent_metrics: ['count'],
      server_pagination: true,
      extra_form_data: { interactive_groupby: ['region'] },
    },
    { ownState: { sortBy: [{ key, desc: false }] } },
  ).queries;

  expect(query.orderby).toEqual([expected]);
});

test('sorts by a percent metric that is not also a metric', () => {
  const [query] = buildQueryUncached(
    {
      ...basicFormData,
      query_mode: QueryMode.Aggregate,
      groupby: ['category'],
      metrics: ['sum'],
      percent_metrics: ['count'],
      server_pagination: true,
    },
    { ownState: { sortBy: [{ key: '%count', desc: false }] } },
  ).queries;

  // the default order is `sum` descending, so this only passes if `%count`
  // resolved to `count`
  expect(query.orderby).toEqual([['count', true]]);
});

test.each([
  ['a null entry', [null]],
  ['an entry without a key', [{ desc: true }]],
  ['an empty list', []],
])('falls back to the default sort for %s in the saved sort', (_, sortBy) => {
  const [query] = buildQueryUncached(
    {
      ...basicFormData,
      query_mode: QueryMode.Aggregate,
      groupby: ['category'],
      metrics: ['count'],
      server_pagination: true,
    },
    { ownState: { sortBy } },
  ).queries;

  expect(query.orderby).toEqual([['count', false]]);
});

test.each([
  ['the main value of a metric', 'Main count', ['count', true]],
  ['the main value of a percent metric', 'Main %count', ['count', true]],
  ['the comparison value of a metric', '# count', ['count', false]],
  ['the difference of a metric', '△ count', ['count', false]],
  ['the percent change of a metric', '% count', ['count', false]],
])(
  'sorts by %s with time comparison and server pagination',
  (_, key, expected) => {
    const [query] = buildQueryUncached(
      {
        ...basicFormData,
        query_mode: QueryMode.Aggregate,
        groupby: ['category'],
        metrics: ['count'],
        percent_metrics: ['count'],
        time_compare: ['1 year ago'],
        comparison_type: 'values',
        time_range: '2020-01-01 : 2021-01-01',
        server_pagination: true,
      },
      { ownState: { sortBy: [{ key, desc: false }] } },
    ).queries;

    expect(query.orderby).toEqual([expected]);
  },
);

test('sorts by the main value of a percent metric on a chart with only percent metrics', () => {
  const [query] = buildQueryUncached(
    {
      ...basicFormData,
      query_mode: QueryMode.Aggregate,
      groupby: ['category'],
      metrics: [],
      percent_metrics: ['count'],
      time_compare: ['1 year ago'],
      comparison_type: 'values',
      time_range: '2020-01-01 : 2021-01-01',
      server_pagination: true,
    },
    { ownState: { sortBy: [{ key: 'Main %count', desc: false }] } },
  ).queries;

  expect(query.orderby).toEqual([['count', true]]);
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

test('semantic aggregate retains a paginated temporal column sort', () => {
  const [query] = buildQueryUncached(
    {
      ...basicFormData,
      datasource: '2__semantic_view',
      query_mode: QueryMode.Aggregate,
      groupby: ['metric_time'],
      metrics: [],
      time_grain_sqla: TimeGranularity.MONTH,
      temporal_columns_lookup: { metric_time: true },
      server_pagination: true,
    },
    { ownState: { sortBy: [{ key: 'metric_time', desc: true }] } },
  ).queries;

  expect(query.orderby).toEqual([['metric_time', false]]);
});

test('semantic aggregate retains an explicit sort-by metric outside selected metrics', () => {
  const [query] = buildQueryUncached({
    ...basicFormData,
    datasource: '2__semantic_view',
    query_mode: QueryMode.Aggregate,
    groupby: ['song_name'],
    metrics: ['sum'],
    timeseries_limit_metric: 'count',
  }).queries;

  // No saved order_desc, so the default direction applies: descending.
  expect(query.orderby).toEqual([['count', false]]);
});

test.each([
  { percentMetrics: [], label: 'groupby only' },
  { percentMetrics: ['count'], label: 'percent metric only' },
])(
  'semantic aggregate rejects stale paginated raw ordering with $label',
  ({ percentMetrics }) => {
    const [query] = buildQueryUncached(
      {
        ...basicFormData,
        datasource: '2__semantic_view',
        query_mode: QueryMode.Aggregate,
        groupby: ['song_name'],
        metrics: [],
        percent_metrics: percentMetrics,
        server_pagination: true,
        all_columns: ['played_at'],
        order_by_cols: ['["played_at",false]'],
      },
      { ownState: { sortBy: [{ key: 'played_at', desc: true }] } },
    ).queries;

    expect(query.columns).toEqual(['song_name']);
    expect(query.orderby).toEqual([]);
  },
);

test.each([
  {
    label: 'dataset raw',
    datasource: '11__table',
    queryMode: QueryMode.Raw,
    metrics: [],
    expectedOrderby: [['artist_name', false]],
  },
  {
    label: 'semantic aggregate',
    datasource: '2__semantic_view',
    queryMode: QueryMode.Aggregate,
    metrics: ['count'],
    expectedOrderby: [['count', false]],
  },
])(
  'preserves $label ordering outside the semantic raw filter',
  ({ datasource, queryMode, metrics, expectedOrderby }) => {
    const [query] = buildQueryUncached({
      ...basicFormData,
      datasource,
      query_mode: queryMode,
      metrics,
      groupby: ['song_name'],
      all_columns: ['played_at'],
      order_by_cols: ['["artist_name",false]'],
    }).queries;

    expect(query.orderby).toEqual(expectedOrderby);
  },
);

test.each([TimeGranularity.DAY, TimeGranularity.MONTH])(
  'preserves ordinary dataset temporal SQL with grain %s',
  grain => {
    const [query] = buildQueryUncached({
      ...basicFormData,
      groupby: ['metric_time'],
      time_grain_sqla: grain,
      temporal_columns_lookup: { metric_time: true },
    }).queries;

    expect(query.columns).toEqual([
      {
        timeGrain: grain,
        columnType: 'BASE_AXIS',
        sqlExpression: 'metric_time',
        label: 'metric_time',
        expressionType: 'SQL',
        isColumnReference: true,
      },
    ]);
  },
);

test('does not mark a semantic SQL expression as a declared column reference', () => {
  const expression: AdhocColumn = {
    expressionType: 'SQL',
    sqlExpression: 'metric_time + 1',
    label: 'shifted_time',
  };
  const [query] = buildQueryUncached({
    ...basicFormData,
    datasource: '2__semantic_view',
    groupby: [expression],
    time_grain_sqla: TimeGranularity.DAY,
    temporal_columns_lookup: { shifted_time: true, metric_time: true },
  }).queries;

  expect(query.columns).toEqual([expression]);
  expect(query.columns?.[0]).not.toHaveProperty('isColumnReference');
});

test('plugin-chart-table buildQuery should add post-processing and ignore duplicate metrics', () => {
  const [query] = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Aggregate,
    metrics: ['aaa', 'aaa'],
    percent_metrics: ['bbb', 'bbb'],
  }).queries;
  expect(query.metrics).toEqual(['aaa', 'bbb']);
  expect(query.post_processing).toEqual([
    {
      operation: 'contribution',
      options: {
        columns: ['bbb'],
        rename_columns: ['%bbb'],
      },
    },
  ]);
});

test('plugin-chart-table buildQuery should not add metrics in raw records mode', () => {
  const [query] = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Raw,
    columns: ['a'],
    metrics: ['aaa', 'aaa'],
    percent_metrics: ['bbb', 'bbb'],
  }).queries;
  expect(query.metrics).toBeUndefined();
  expect(query.post_processing).toEqual([]);
});

test('plugin-chart-table buildQuery should not add post-processing when there is no percent metric', () => {
  const [query] = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Aggregate,
    metrics: ['aaa'],
    percent_metrics: [],
  }).queries;
  expect(query.metrics).toEqual(['aaa']);
  expect(query.post_processing).toEqual([]);
});

test('plugin-chart-table buildQuery should not add post-processing in raw records mode', () => {
  const [query] = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Raw,
    metrics: ['aaa'],
    columns: ['rawcol'],
    percent_metrics: ['ccc'],
  }).queries;
  expect(query.metrics).toBeUndefined();
  expect(query.columns).toEqual(['rawcol']);
  expect(query.post_processing).toEqual([]);
});

// A missing direction takes the control's default, descending, as on the
// server. Saved charts can carry a null, which sorts ascending like false.
test.each([
  { orderDesc: true, expectedAscending: false },
  { orderDesc: false, expectedAscending: true },
  { orderDesc: undefined, expectedAscending: false },
  { orderDesc: null, expectedAscending: true },
])(
  'plugin-chart-table buildQuery orders by the sort-by metric in aggregate mode when order_desc is $orderDesc',
  ({ orderDesc, expectedAscending }) => {
    const [query] = buildQueryCached({
      ...basicFormData,
      query_mode: QueryMode.Aggregate,
      groupby: ['col1'],
      metrics: ['first_metric', 'sort_metric'],
      timeseries_limit_metric: 'sort_metric',
      order_desc: orderDesc as boolean | undefined,
    }).queries;
    expect(query.orderby).toEqual([['sort_metric', expectedAscending]]);
  },
);

test('plugin-chart-table buildQuery orders by the first metric descending in aggregate mode without a sort-by metric', () => {
  const [query] = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Aggregate,
    groupby: ['col1'],
    metrics: ['first_metric', 'second_metric'],
    order_desc: false,
  }).queries;
  expect(query.orderby).toEqual([['first_metric', false]]);
});

test('plugin-chart-table buildQuery maps order_by_cols to orderby in raw records mode', () => {
  const [query] = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Raw,
    columns: ['col1', 'col2'],
    order_by_cols: ['["col1", true]', '["col2", false]'],
  }).queries;
  expect(query.orderby).toEqual([
    ['col1', true],
    ['col2', false],
  ]);
});
test('plugin-chart-table buildQuery should prefer extra_form_data.time_grain_sqla over formData.time_grain_sqla', () => {
  const [query] = buildQueryCached({
    ...basicFormData,
    groupby: ['col1'],
    query_mode: QueryMode.Aggregate,
    time_grain_sqla: TimeGranularity.MONTH,
    extra_form_data: { time_grain_sqla: TimeGranularity.QUARTER },
    temporal_columns_lookup: { col1: true },
  }).queries;
  expect(query.columns?.[0]).toEqual({
    timeGrain: TimeGranularity.QUARTER,
    columnType: 'BASE_AXIS',
    sqlExpression: 'col1',
    label: 'col1',
    expressionType: 'SQL',
    isColumnReference: true,
  });
});
test('plugin-chart-table buildQuery should fallback to formData.time_grain_sqla if extra_form_data.time_grain_sqla is not set', () => {
  const [query] = buildQueryCached({
    ...basicFormData,
    time_grain_sqla: TimeGranularity.MONTH,
    groupby: ['col1'],
    query_mode: QueryMode.Aggregate,
    temporal_columns_lookup: { col1: true },
  }).queries;
  expect(query.columns?.[0]).toEqual({
    timeGrain: TimeGranularity.MONTH,
    columnType: 'BASE_AXIS',
    sqlExpression: 'col1',
    label: 'col1',
    expressionType: 'SQL',
    isColumnReference: true,
  });
});
test('plugin-chart-table buildQuery should retain percent-metric post-processing on the summary (show_totals) query', () => {
  // #37627: the summary row dropped post_processing, so percent-metric
  // columns came back empty. The totals query must recompute them.
  const { queries } = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Aggregate,
    metrics: ['count'],
    percent_metrics: ['sum_sales'],
    show_totals: true,
  });
  // Main query carries the contribution op for the percent metric ...
  expect(queries[0].post_processing).toEqual([
    expect.objectContaining({ operation: 'contribution' }),
  ]);
  // ... and so must the summary query (queries[1]).
  expect(queries[1].post_processing).toEqual(queries[0].post_processing);
});
test('plugin-chart-table buildQuery should include time_grain_sqla in extras if temporal colum is used and keep the rest', () => {
  const { queries } = buildQueryCached({
    ...extraQueryFormData,
    temporal_columns_lookup: { col1: true },
  });
  // Extras in regular query
  expect(queries[0].extras?.time_grain_sqla).toEqual(TimeGranularity.MONTH);
  expect(queries[0].extras?.where).toEqual("(status IN ('In Process'))");
  // Extras in summary query
  expect(queries[1].extras?.time_grain_sqla).toEqual(TimeGranularity.MONTH);
  expect(queries[1].extras?.where).toEqual("(status IN ('In Process'))");
});

const baseFormDataWithPercents: TableChartFormData = {
  ...basicFormData,
  query_mode: QueryMode.Aggregate,
  metrics: ['count'],
  percent_metrics: ['sum_sales'],
  groupby: ['category'],
};

test('plugin-chart-table buildQuery Percent Metric Calculation Modes should default to row_limit mode with single query', () => {
  const { queries } = buildQueryCached(baseFormDataWithPercents);

  expect(queries).toHaveLength(1);
  expect(queries[0].metrics).toEqual(['count', 'sum_sales']);
  expect(queries[0].post_processing).toEqual([
    {
      operation: 'contribution',
      options: {
        columns: ['sum_sales'],
        rename_columns: ['%sum_sales'],
      },
    },
  ]);
});

test('plugin-chart-table buildQuery Percent Metric Calculation Modes should create extra query in all_records mode', () => {
  const formData = {
    ...baseFormDataWithPercents,
    percent_metric_calculation: 'all_records',
  };

  const { queries } = buildQueryCached(formData);

  expect(queries).toHaveLength(2);

  expect(queries[0].post_processing).toEqual([
    {
      operation: 'contribution',
      options: {
        columns: ['sum_sales'],
        rename_columns: ['%sum_sales'],
      },
    },
  ]);

  expect(queries[1]).toMatchObject({
    columns: [],
    metrics: ['sum_sales'],
    post_processing: [],
    row_limit: 0,
    row_offset: 0,
    orderby: [],
    is_timeseries: false,
  });
});

test('plugin-chart-table buildQuery Percent Metric Calculation Modes should work with show_totals in all_records mode', () => {
  const formData = {
    ...baseFormDataWithPercents,
    percent_metric_calculation: 'all_records',
    show_totals: true,
  };

  const { queries } = buildQueryCached(formData);

  expect(queries).toHaveLength(3);
  expect(queries[1].metrics).toEqual(['sum_sales']);
  expect(queries[2].metrics).toEqual(['count', 'sum_sales']);
});

test('plugin-chart-table buildQuery Percent Metric Calculation Modes should handle empty percent_metrics in all_records mode', () => {
  const formData = {
    ...basicFormData,
    query_mode: QueryMode.Aggregate,
    metrics: ['count'],
    percent_metrics: [],
    percent_metric_calculation: 'all_records',
    groupby: ['category'],
  };

  const { queries } = buildQueryCached(formData);

  expect(queries).toHaveLength(1);
  expect(queries[0].post_processing).toEqual([]);
});

test('plugin-chart-table buildQuery Percent Metric Calculation Modes should reapply contribution op to totals query in row_limit mode', () => {
  // Regression test for #37627: with a percent metric and Show Summary
  // (show_totals) enabled, the totals query must rename percent-metric
  // columns (`metric` -> `%metric`) so the footer can look them up.
  // Otherwise the totals row renders 0.000%.
  const formData = {
    ...baseFormDataWithPercents,
    show_totals: true,
  };

  const { queries } = buildQueryCached(formData);

  // row_limit mode + show_totals -> [main, totals].
  expect(queries).toHaveLength(2);

  const contributionRule = {
    operation: 'contribution',
    options: {
      columns: ['sum_sales'],
      rename_columns: ['%sum_sales'],
    },
  };

  expect(queries[1]).toMatchObject({
    columns: [],
    post_processing: [contributionRule],
  });
});

test('plugin-chart-table buildQuery Percent Metric Calculation Modes should omit time-comparison op from totals post_processing', () => {
  // The totals query must reuse ONLY the contribution rule; the
  // time-comparison operator from the main query must not run against
  // the single-row totals query.
  const formData = {
    ...baseFormDataWithPercents,
    show_totals: true,
    time_compare: ['1 year ago'],
    comparison_type: 'values',
  };

  const { queries } = buildQueryCached(formData);

  // row_limit mode + show_totals -> [main, totals].
  expect(queries).toHaveLength(2);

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

test('plugin-chart-table buildQuery Percent Metric Calculation Modes should leave totals post_processing empty without percent metrics', () => {
  const formData = {
    ...basicFormData,
    query_mode: QueryMode.Aggregate,
    metrics: ['count'],
    percent_metrics: [],
    groupby: ['category'],
    show_totals: true,
  };

  const { queries } = buildQueryCached(formData);

  expect(queries).toHaveLength(2);
  expect(queries[1].post_processing).toEqual([]);
});

const simpleMetric = {
  expressionType: 'SIMPLE' as const,
  column: { column_name: 'sales' },
  aggregate: 'SUM' as const,
  label: 'sum_sales',
};

test("plugin-chart-table buildQuery Totals Aggregation defaults to each metric's own aggregate", () => {
  const { queries } = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Aggregate,
    metrics: [simpleMetric],
    groupby: ['category'],
    show_totals: true,
  });

  expect(queries).toHaveLength(2);
  expect(queries[1].metrics).toEqual([simpleMetric]);
});

test('plugin-chart-table buildQuery Totals Aggregation keeps COUNT_DISTINCT in the summary row by default', () => {
  // Overriding this to SUM sums the counted column instead of counting
  // it, which is meaningless on a numeric id and is rejected outright by
  // the database on a non-numeric one (e.g. a uuid).
  const countDistinctMetric = {
    expressionType: 'SIMPLE' as const,
    column: { column_name: 'contract_id' },
    aggregate: 'COUNT_DISTINCT' as const,
    label: 'contracts',
  };
  const { queries } = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Aggregate,
    metrics: [countDistinctMetric],
    groupby: ['category'],
    show_totals: true,
  });

  expect(queries[1].metrics).toEqual([countDistinctMetric]);
});

test('plugin-chart-table buildQuery Totals Aggregation overrides simple metric aggregate with totals_aggregate for the summary query only', () => {
  const { queries } = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Aggregate,
    metrics: [simpleMetric],
    groupby: ['category'],
    show_totals: true,
    totals_aggregate: 'AVG',
  });

  expect(queries).toHaveLength(2);
  // Main query keeps the metric's own aggregation.
  expect(queries[0].metrics).toEqual([simpleMetric]);
  // Summary query uses the chosen totals aggregate instead.
  expect(queries[1].metrics).toEqual([{ ...simpleMetric, aggregate: 'AVG' }]);
});

test('plugin-chart-table buildQuery Totals Aggregation leaves custom SQL and saved metrics untouched in the summary query', () => {
  const sqlMetric = {
    expressionType: 'SQL' as const,
    sqlExpression: 'COUNT(DISTINCT user_id)',
    label: 'unique_users',
  };
  const { queries } = buildQueryCached({
    ...basicFormData,
    query_mode: QueryMode.Aggregate,
    metrics: [simpleMetric, sqlMetric, 'saved_metric'],
    groupby: ['category'],
    show_totals: true,
    totals_aggregate: 'AVG',
  });

  expect(queries[1].metrics).toEqual([
    { ...simpleMetric, aggregate: 'AVG' },
    sqlMetric,
    'saved_metric',
  ]);
});

const baseFormDataWithServerPagination: TableChartFormData = {
  ...basicFormData,
  query_mode: QueryMode.Aggregate,
  metrics: ['count'],
  server_pagination: true,
  search_filter: 'A',
  groupby: ['category'],
};

const ownState = {
  searchText: 'A',
  searchColumn: 'category',
};

test('plugin-chart-table buildQuery Testing for server pagination with search filter includes search filter in query payload when server pagination is enabled', () => {
  const { queries } = buildQueryCached(baseFormDataWithServerPagination, {
    ownState,
  });

  expect(queries[0].filters).toEqual(
    expect.arrayContaining([
      expect.objectContaining({
        col: `${ownState.searchColumn}`,
        op: 'ILIKE',
        val: `${ownState.searchText}%`,
      }),
    ]),
  );
});

test('plugin-chart-table buildQuery Testing for server pagination with search filter keeps the requested page while a search is active', () => {
  const formData = { ...baseFormDataWithServerPagination, slice_id: 108 };
  const request = (currentPage: number) =>
    buildQueryCached(formData, {
      ownState: { ...ownState, currentPage, pageSize: 20 },
    }).queries[0].row_offset;

  expect([request(0), request(1), request(2)]).toEqual([0, 20, 40]);
});

test('plugin-chart-table buildQuery Testing for server pagination with search filter does not include search filter when not provided', () => {
  const { queries } = buildQueryCached(
    {
      ...baseFormDataWithServerPagination,
      server_pagination: false,
    },
    { ownState },
  );

  expect(queries[0].filters?.some(f => f.op === 'ILIKE')).toBeFalsy();
});

test('plugin-chart-table buildQuery Testing for server pagination with search filter uses user row limit when it is lower than server page size', () => {
  const { queries } = buildQueryCached(
    {
      ...baseFormDataWithServerPagination,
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

test('plugin-chart-table buildQuery Testing for server pagination with search filter limits server page size by remaining rows inside user row limit', () => {
  const { queries } = buildQueryCached(
    {
      ...baseFormDataWithServerPagination,
      row_limit: 120,
      server_page_length: 50,
      slice_id: 102,
    },
    {
      ownState: {
        currentPage: 2,
        pageSize: 50,
        sortBy: [{ key: 'category', desc: true }],
      },
    },
  );

  expect(queries[0]).toMatchObject({
    orderby: [['category', false]],
    row_limit: 20,
    row_offset: 100,
  });
  expect(queries[1]).toMatchObject({
    is_rowcount: true,
    row_limit: 120,
    row_offset: 0,
  });
});

test('plugin-chart-table buildQuery Testing for server pagination with search filter clamps pages beyond the row limit instead of emitting row_limit: 0', () => {
  const { queries } = buildQueryCached(
    {
      ...baseFormDataWithServerPagination,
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

test('plugin-chart-table buildQuery Testing for server pagination with search filter restores the full first-page row limit after a filter change reset', () => {
  // Uncached export lets us seed cachedChanges directly.
  const { queries } = buildQueryUncached(
    {
      ...baseFormDataWithServerPagination,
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
          104: [{ col: 'category', op: '==', val: 'previous' }],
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

test('plugin-chart-table buildQuery Testing for server pagination with search filter persists the user page size, not the capped limit, on filter reset', () => {
  const setDataMask = jest.fn();
  buildQueryUncached(
    {
      ...baseFormDataWithServerPagination,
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
          106: [{ col: 'category', op: '==', val: 'previous' }],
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

test('plugin-chart-table buildQuery Testing for server pagination with search filter compares BigInt filter values without throwing', () => {
  // Integers outside the safe range arrive as native BigInt values
  // (json-bigint), e.g. from a cross filter on a large ID column.
  const { queries } = buildQueryUncached(
    {
      ...baseFormDataWithServerPagination,
      slice_id: 107,
      extra_form_data: {
        filters: [{ col: 'id', op: 'IN', val: [BigInt('9007199254740993')] }],
      },
    },
    {
      ownState: { currentPage: 2, pageSize: 50 },
      extras: {
        cachedChanges: {
          107: [{ col: 'id', op: 'IN', val: [BigInt('9007199254740995')] }],
        },
      },
      hooks: { setDataMask: jest.fn(), setCachedChanges: jest.fn() },
    },
  );

  expect(queries[0]).toMatchObject({ row_offset: 0 });
});

test('plugin-chart-table buildQuery Testing for server pagination with search filter falls back to the page size when no row limit is configured', () => {
  const { queries } = buildQueryCached(
    {
      ...baseFormDataWithServerPagination,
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

test('preserves saved semantic pagination and ordering until an explicit edit', () => {
  const saved: TableChartFormData = Object.freeze({
    ...basicFormData,
    datasource: '1__semantic_view',
    query_mode: QueryMode.Aggregate,
    metrics: ['count'],
    groupby: ['category'],
    server_pagination: true,
    server_page_length: 2,
    row_limit: 100,
  });
  const ownState = Object.freeze({
    currentPage: 1,
    pageSize: 2,
    sortBy: [{ key: 'category', desc: false }],
  });
  const { queries } = buildQueryUncached(saved, { ownState });
  expect(queries[0]).toMatchObject({
    row_offset: 2,
    row_limit: 2,
    orderby: [['category', true]],
  });
  expect(queries[1]).toMatchObject({ is_rowcount: true, row_offset: 0 });
  expect(saved.server_pagination).toBe(true);
  expect(ownState.currentPage).toBe(1);

  const edited = buildQueryUncached(
    { ...saved, server_pagination: false },
    { ownState },
  );
  expect(edited.queries[0].row_offset ?? 0).toBe(0);
  expect(edited.queries).toHaveLength(1);
  expect(saved.server_pagination).toBe(true);
});

test.each(['csv', 'xlsx'])(
  'retains semantic %s download offset behavior',
  resultFormat => {
    const { queries } = buildQueryUncached(
      {
        ...basicFormData,
        datasource: '1__semantic_view',
        server_pagination: true,
        server_page_length: 2,
        row_limit: 100,
        result_format: resultFormat,
      },
      { ownState: { currentPage: 1, pageSize: 2 } },
    );
    expect(queries[0]).toMatchObject({ row_offset: 0, row_limit: 100 });
  },
);

const pagedFormData = (value: string): TableChartFormData => ({
  ...basicFormData,
  query_mode: QueryMode.Aggregate,
  groupby: ['category'],
  metrics: ['count'],
  server_pagination: true,
  server_page_length: 10,
  row_limit: 100,
  slice_id: 201,
  adhoc_filters: [
    {
      expressionType: 'SIMPLE',
      subject: 'category',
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
      cachedChanges: { 201: [{ col: 'category', op: '==', val: 'a' }] },
    },
    hooks: { setDataMask, setCachedChanges: jest.fn() },
  });

  expect(queries[0].row_offset).toBe(0);
  expect(setDataMask).not.toHaveBeenCalled();
});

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

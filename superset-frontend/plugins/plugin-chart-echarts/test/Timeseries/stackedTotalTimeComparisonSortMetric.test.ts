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
  ChartDataResponseResult,
  DataRecord,
  isPostProcessingPivot,
  PostProcessingRename,
  QueryObject,
} from '@superset-ui/core';
import buildQuery from '../../src/Timeseries/buildQuery';
import transformProps from '../../src/Timeseries/transformProps';
import { DEFAULT_FORM_DATA } from '../../src/Timeseries/constants';
import {
  EchartsTimeseriesChartProps,
  EchartsTimeseriesFormData,
  EchartsTimeseriesSeriesType,
} from '../../src/Timeseries/types';
import { createEchartsTimeseriesTestChartProps } from '../helpers';

// A stacked bar chart with "Only Total" labels, a time comparison, and the
// axis sorted by a metric that is not one of the displayed metrics (#43068).
// buildQuery appends that sort-only metric to the queried metrics, so the
// time-offset join returns a `sort_metric__1 year ago` column for it as well.
// The pivot is what decides whether that column survives into the response.

const DAY_1 = Date.UTC(2026, 0, 1);
const DAY_2 = Date.UTC(2026, 0, 2);
const OFFSET = '1 year ago';

// transformProps reads camelCase keys from `formData` and snake_case keys from
// `rawFormData`; the test helper hands the same object to both.
const baseFormData = {
  datasource: '5__table',
  viz_type: 'echarts_timeseries_bar',
  seriesType: EchartsTimeseriesSeriesType.Bar,
  colorScheme: 'bnbColors',
  granularity_sqla: 'ds',
  x_axis: 'ds',
  xAxis: 'ds',
  time_grain_sqla: 'P1D',
  metrics: ['SF', 'NY', 'Boston'],
  groupby: [],
  stack: true,
  showValue: true,
  onlyTotal: true,
  timeseries_limit_metric: 'sort_metric',
  x_axis_sort: 'sort_metric',
  xAxisSort: 'sort_metric',
  x_axis_sort_asc: true,
  xAxisSortAsc: true,
  time_compare: [OFFSET],
  timeCompare: [OFFSET],
  comparison_type: 'values',
  comparisonType: 'values',
};

type BuildQueryFormData = Parameters<typeof buildQuery>[0];

type Series = {
  name: string;
  data: [number, number][];
  label: {
    formatter: (params: {
      value: [number, number];
      dataIndex: number;
      seriesIndex: number;
    }) => string;
  };
};

function getPivot(query: QueryObject) {
  const pivot = query.post_processing?.find(isPostProcessingPivot);
  if (!pivot) {
    throw new Error('expected the query to be pivoted');
  }
  return pivot.options;
}

function getRename(query: QueryObject): PostProcessingRename | undefined {
  return query.post_processing!.find(op => op?.operation === 'rename') as
    | PostProcessingRename
    | undefined;
}

// Applies the query's own pivot and rename to raw rows the way the backend
// does for an ungrouped chart: `pandas_postprocessing.pivot` keeps only the
// index plus the aggregate keys (`values=aggregates.keys()`), and the flat
// rename maps those keys to their display labels.
function postProcessUngrouped(
  query: QueryObject,
  rawRows: DataRecord[],
): DataRecord[] {
  const { index, aggregates } = getPivot(query);
  const renames = getRename(query)?.options.columns ?? {};
  const kept = [...index, ...Object.keys(aggregates ?? {})];
  return rawRows.map(row =>
    Object.fromEntries(
      kept.map(column => [renames[column] ?? column, row[column]]),
    ),
  );
}

function render(
  formData: Record<string, unknown>,
  data: DataRecord[],
  labelMap: Record<string, string[]>,
) {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: DEFAULT_FORM_DATA,
    defaultVizType: 'echarts_timeseries_bar',
    formData: formData as Partial<EchartsTimeseriesFormData>,
    queriesData: [
      {
        data,
        label_map: labelMap,
        colnames: Object.keys(data[0]),
        coltypes: [],
        rowcount: data.length,
      } as unknown as ChartDataResponseResult,
    ],
  });
  const series = transformProps(chartProps).echartOptions.series as Series[];
  return {
    seriesNames: series.map(({ name }) => name).sort(),
    // With `onlyTotal` only the topmost series carries a label at each x
    // value, and that label is the stacked total.
    totals: series
      .flatMap((entry, seriesIndex) =>
        entry.data.map((value, dataIndex) =>
          entry.label.formatter({ value, dataIndex, seriesIndex }),
        ),
      )
      .filter(label => label !== ''),
    // The sum of every rendered series at each x value: what is drawn.
    renderedSums: series[0].data.map((_, dataIndex) =>
      String(series.reduce((sum, entry) => sum + entry.data[dataIndex][1], 0)),
    ),
  };
}

test('the time-comparison pivot keeps the sort-only metric but drops its offset column (#43068)', () => {
  const [query] = buildQuery(baseFormData as BuildQueryFormData).queries;

  expect(query.metrics).toContain('sort_metric');
  expect(query.time_offsets).toEqual([OFFSET]);
  expect(Object.keys(getPivot(query).aggregates ?? {})).toEqual(
    expect.arrayContaining(['SF', 'SF__1 year ago', 'sort_metric']),
  );
  expect(getPivot(query).aggregates).not.toHaveProperty(
    'sort_metric__1 year ago',
  );
});

test('stacked Only Total excludes the sort-only metric and its time-comparison column (#43068)', () => {
  const [query] = buildQuery(baseFormData as BuildQueryFormData).queries;
  // What the query returns before post-processing: every queried metric,
  // including the sort-only one, plus its `__<offset>` column from the join.
  const rawRows: DataRecord[] = [
    {
      ds: DAY_1,
      SF: 32,
      NY: 0,
      Boston: 0,
      sort_metric: 2,
      'SF__1 year ago': 16,
      'NY__1 year ago': 0,
      'Boston__1 year ago': 0,
      'sort_metric__1 year ago': 100,
    },
    {
      ds: DAY_2,
      SF: 33,
      NY: 0,
      Boston: 0,
      sort_metric: 3,
      'SF__1 year ago': 16,
      'NY__1 year ago': 0,
      'Boston__1 year ago': 0,
      'sort_metric__1 year ago': 100,
    },
  ];
  const data = postProcessUngrouped(query, rawRows);

  expect(Object.keys(data[0]).sort()).toEqual([
    'Boston',
    'Boston, 1 year ago',
    'NY',
    'NY, 1 year ago',
    'SF',
    'SF, 1 year ago',
    'ds',
    'sort_metric',
  ]);

  const { seriesNames, totals, renderedSums } = render(baseFormData, data, {
    ds: ['ds'],
    SF: ['SF'],
    NY: ['NY'],
    Boston: ['Boston'],
    sort_metric: ['sort_metric'],
    'SF, 1 year ago': ['SF', OFFSET],
    'NY, 1 year ago': ['NY', OFFSET],
    'Boston, 1 year ago': ['Boston', OFFSET],
  });

  expect(seriesNames).toEqual([
    'Boston',
    'Boston, 1 year ago',
    'NY',
    'NY, 1 year ago',
    'SF',
    'SF, 1 year ago',
  ]);
  // The labels add up the rendered series only (SF 32/33 plus its shifted
  // 16): neither sort_metric (2, 3) nor its shifted column (100) is counted.
  expect(renderedSums).toEqual(['48', '49']);
  expect(totals).toEqual(renderedSums);
});

test('stacked Only Total excludes the sort-only metric and its time-comparison column with dimensions (#43068)', () => {
  const formData = { ...baseFormData, groupby: ['region'] };
  const [query] = buildQuery(formData as BuildQueryFormData).queries;

  expect(getPivot(query).columns).toEqual(['region']);
  expect(getPivot(query).aggregates).not.toHaveProperty(
    'sort_metric__1 year ago',
  );

  // The response the backend returns for this query (pivot by region, rename,
  // flatten), with `label_map` built from the flattened column names.
  const row = (ds: number, sf: number, sort: number): DataRecord => ({
    ds,
    'SF, East': sf,
    'SF, West': sf,
    'NY, East': 0,
    'NY, West': 0,
    'Boston, East': 0,
    'Boston, West': 0,
    'SF, 1 year ago, East': 16,
    'SF, 1 year ago, West': 16,
    'NY, 1 year ago, East': 0,
    'NY, 1 year ago, West': 0,
    'Boston, 1 year ago, East': 0,
    'Boston, 1 year ago, West': 0,
    'sort_metric, East': sort,
    'sort_metric, West': sort,
  });
  const data = [row(DAY_1, 32, 2), row(DAY_2, 33, 3)];
  const labelMap: Record<string, string[]> = {
    ds: ['ds'],
    region: ['region'],
    SF: ['SF'],
    NY: ['NY'],
    Boston: ['Boston'],
    sort_metric: ['sort_metric'],
  };
  Object.keys(data[0])
    .filter(column => column !== 'ds')
    .forEach(column => {
      const parts = column.split(', ');
      const region = parts.pop()!;
      labelMap[column] = [parts.join(', '), region];
    });

  const { seriesNames, totals, renderedSums } = render(
    formData,
    data,
    labelMap,
  );

  expect(seriesNames.some(name => name.startsWith('sort_metric'))).toBe(false);
  expect(seriesNames).toHaveLength(12);
  // East + West, observed (64/66) plus shifted (32); no sort_metric columns.
  expect(renderedSums).toEqual(['96', '98']);
  expect(totals).toEqual(renderedSums);
});

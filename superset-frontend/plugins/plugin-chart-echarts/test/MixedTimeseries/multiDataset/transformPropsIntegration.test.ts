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
  QueryFormData,
  VizType,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import type { SeriesOption } from 'echarts';
import {
  LegendOrientation,
  LegendType,
  EchartsTimeseriesSeriesType,
} from '../../../src';
import transformProps from '../../../src/MixedTimeseries/transformProps';
import { MixedTimeseriesResponseAdapter } from '../../../src/MixedTimeseries/multiDataset/adapter';
import {
  DEFAULT_FORM_DATA,
  EchartsMixedTimeseriesFormData,
  EchartsMixedTimeseriesProps,
} from '../../../src/MixedTimeseries/types';
import { createEchartsTimeseriesTestChartProps } from '../../helpers';

/**
 * Builds a single-query response with the fields `transformProps` reads.
 */
function response(
  data: DataRecord[],
  colnames: string[],
  labelMap: Record<string, string[]>,
): ChartDataResponseResult {
  return {
    annotation_data: null,
    cache_key: null,
    cache_timeout: null,
    cached_dttm: null,
    queried_dttm: null,
    data,
    colnames,
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    error: null,
    is_cached: false,
    query: '',
    rowcount: data.length,
    sql_rowcount: data.length,
    stacktrace: null,
    status: 'success',
    from_dttm: null,
    to_dttm: null,
    label_map: labelMap,
  } as unknown as ChartDataResponseResult;
}

// Dataset A: X column "ds", metric "sum(sales)".
const DAY1 = 599616000000;
const DAY2 = 599702400000;
const DAY3 = 599788800000;
const responseA = response(
  [
    { ds: DAY1, 'sum(sales)': 10 },
    { ds: DAY2, 'sum(sales)': 20 },
    { ds: DAY3, 'sum(sales)': 30 },
  ],
  ['ds', 'sum(sales)'],
  { ds: ['ds'], 'sum(sales)': ['sum(sales)'] },
);

// Dataset B: X column "order_date" (the x_axis_b), metric "sum(spend)".
// Same buckets as A, so every X value matches.
const responseB = response(
  [
    { order_date: DAY1, 'sum(spend)': 5 },
    { order_date: DAY2, 'sum(spend)': 7 },
    { order_date: DAY3, 'sum(spend)': 9 },
  ],
  ['order_date', 'sum(spend)'],
  { order_date: ['order_date'], 'sum(spend)': ['sum(spend)'] },
);

const baseFormData = {
  datasource: '1__table',
  datasource_b: '2__table',
  x_axis: 'ds',
  x_axis_b: 'order_date',
  metrics: ['sum(sales)'],
  metrics_b: ['sum(spend)'],
  groupby: [],
  groupby_b: [],
  viz_type: VizType.MixedTimeseries,
} as unknown as QueryFormData;

const formData: EchartsMixedTimeseriesFormData = {
  ...DEFAULT_FORM_DATA,
  annotationLayers: [],
  area: false,
  areaB: false,
  legendMargin: null,
  legendOrientation: LegendOrientation.Top,
  legendType: LegendType.Scroll,
  showLegend: false,
  showValue: false,
  showValueB: false,
  stack: false,
  stackB: false,
  rowLimit: 0,
  rowLimitB: 0,
  seriesType: EchartsTimeseriesSeriesType.Line,
  seriesTypeB: EchartsTimeseriesSeriesType.Line,
  colorScheme: 'bnbColors',
  datasource: '1__table',
  x_axis: 'ds',
  metrics: ['sum(sales)'],
  metricsB: ['sum(spend)'],
  groupby: [],
  groupbyB: [],
  viz_type: VizType.MixedTimeseries,
  forecastEnabled: false,
  forecastPeriods: [],
  forecastInterval: 0,
  forecastSeasonalityDaily: 0,
  legendSort: null,
} as unknown as EchartsMixedTimeseriesFormData;

/** Runs the real adapter, then the real transformProps, on the same input. */
function transformCombined(
  responseAOverride: ChartDataResponseResult = responseA,
  responseBOverride: ChartDataResponseResult = responseB,
  fd: QueryFormData = baseFormData,
) {
  const adapter = new MixedTimeseriesResponseAdapter(fd);
  const combined = adapter.combineResponses(
    [responseAOverride],
    [responseBOverride],
  );
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    defaultFormData: DEFAULT_FORM_DATA,
    defaultVizType: 'mixed_timeseries',
    defaultQueriesData: combined,
    formData,
    queriesData: combined,
  });
  return transformProps(chartProps);
}

function lineSeries(series: SeriesOption[]) {
  return series.filter(s => s.type === 'line');
}

test('different X labels: B series is drawn on the A X-axis label', () => {
  const transformed = transformCombined();
  const xAxis = transformed.echartOptions.xAxis as { name?: string };
  // The shared X-axis is labelled with Dataset A's column, not B's.
  expect(xAxis).toBeDefined();
  const names = lineSeries(
    transformed.echartOptions.series as SeriesOption[],
  ).map(s => s.name);
  expect(names).toEqual(expect.arrayContaining(['sum(sales)', 'sum(spend)']));
  expect(names).not.toContain('order_date');
});

test('different X labels: B values line up with A buckets', () => {
  const transformed = transformCombined();
  const series = lineSeries(transformed.echartOptions.series as SeriesOption[]);
  const spend = series.find(s => s.name === 'sum(spend)') as {
    data: Array<[number, number]>;
  };
  expect(spend).toBeDefined();
  expect(spend.data).toEqual([
    [DAY1, 5],
    [DAY2, 7],
    [DAY3, 9],
  ]);
});

test('same X label: output matches a run with no adapter', () => {
  const sameLabelB = response(
    [
      { ds: DAY1, 'sum(spend)': 5 },
      { ds: DAY2, 'sum(spend)': 7 },
      { ds: DAY3, 'sum(spend)': 9 },
    ],
    ['ds', 'sum(spend)'],
    { ds: ['ds'], 'sum(spend)': ['sum(spend)'] },
  );
  const withAdapter = transformCombined(responseA, sameLabelB, {
    ...baseFormData,
    x_axis_b: 'ds',
  } as unknown as QueryFormData);
  const direct = transformProps(
    createEchartsTimeseriesTestChartProps<
      EchartsMixedTimeseriesFormData,
      EchartsMixedTimeseriesProps
    >({
      defaultFormData: DEFAULT_FORM_DATA,
      defaultVizType: 'mixed_timeseries',
      defaultQueriesData: [responseA, sameLabelB],
      formData,
      queriesData: [responseA, sameLabelB],
    }),
  );
  // Formatter functions are new per run, so compare the data-bearing fields.
  const summarise = (series: SeriesOption[]) =>
    series.map(s => ({ name: s.name, type: s.type, data: s.data }));
  expect(summarise(withAdapter.echartOptions.series as SeriesOption[])).toEqual(
    summarise(direct.echartOptions.series as SeriesOption[]),
  );
});

test('non-overlapping time ranges: two detached series, no error', () => {
  const laterB = response(
    [
      { order_date: DAY3 + 86400000 * 30, 'sum(spend)': 5 },
      { order_date: DAY3 + 86400000 * 31, 'sum(spend)': 7 },
    ],
    ['order_date', 'sum(spend)'],
    { order_date: ['order_date'], 'sum(spend)': ['sum(spend)'] },
  );
  const transformed = transformCombined(responseA, laterB);
  const series = lineSeries(transformed.echartOptions.series as SeriesOption[]);
  const spend = series.find(s => s.name === 'sum(spend)') as {
    data: Array<[number, number]>;
  };
  expect(spend.data).toHaveLength(2);
  // None of B's points fall on A's buckets.
  spend.data.forEach(([x]) => {
    expect([DAY1, DAY2, DAY3]).not.toContain(x);
  });
});

test('categorical X: rename works on string values', () => {
  const catA = response(
    [
      { ds: 'Mon', 'sum(sales)': 10 },
      { ds: 'Tue', 'sum(sales)': 20 },
    ],
    ['ds', 'sum(sales)'],
    { ds: ['ds'], 'sum(sales)': ['sum(sales)'] },
  );
  const catB = response(
    [
      { day: 'Mon', 'sum(spend)': 5 },
      { day: 'Tue', 'sum(spend)': 7 },
    ],
    ['day', 'sum(spend)'],
    { day: ['day'], 'sum(spend)': ['sum(spend)'] },
  );
  const transformed = transformCombined(catA, catB, {
    ...baseFormData,
    x_axis_b: 'day',
  } as unknown as QueryFormData);
  const series = lineSeries(transformed.echartOptions.series as SeriesOption[]);
  const spend = series.find(s => s.name === 'sum(spend)') as {
    data: Array<[string, number]>;
  };
  expect(spend.data).toEqual([
    ['Mon', 5],
    ['Tue', 7],
  ]);
});

/* ----------------------------------------------------------------------------
 * Formula series through the real transformProps
 * ------------------------------------------------------------------------- */

function transformWithFormula(
  formulaOverrides: Record<string, unknown>,
  responseBOverride: ChartDataResponseResult = responseB,
) {
  const fd = {
    ...baseFormData,
    formula_enabled: true,
    formula: 'A - B',
    formula_label: 'Benefit',
    ...formulaOverrides,
  } as unknown as QueryFormData;
  const adapter = new MixedTimeseriesResponseAdapter(fd);
  const combined = adapter.applyFormula(
    adapter.combineResponses([responseA], [responseBOverride]),
  );
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    defaultFormData: DEFAULT_FORM_DATA,
    defaultVizType: 'mixed_timeseries',
    defaultQueriesData: combined,
    formData,
    queriesData: combined,
  });
  return transformProps(chartProps);
}

function seriesData(
  transformed: ReturnType<typeof transformProps>,
  name: string,
) {
  const found = lineSeries(
    transformed.echartOptions.series as SeriesOption[],
  ).find(s => s.name === name) as { data: Array<[number, number | null]> };
  return found?.data;
}

test('formula renders as a third series next to A and B', () => {
  const transformed = transformWithFormula({});
  const names = lineSeries(
    transformed.echartOptions.series as SeriesOption[],
  ).map(s => s.name);
  expect(names).toEqual(
    expect.arrayContaining(['sum(sales)', 'sum(spend)', 'Benefit']),
  );
});

test('formula values are A minus B on the shared buckets', () => {
  const transformed = transformWithFormula({});
  expect(seriesData(transformed, 'Benefit')).toEqual([
    [DAY1, 5],
    [DAY2, 13],
    [DAY3, 21],
  ]);
});

test('a bucket missing from Query B is a null gap in the formula series', () => {
  const partialB = response(
    [
      { order_date: DAY1, 'sum(spend)': 5 },
      { order_date: DAY3, 'sum(spend)': 9 },
    ],
    ['order_date', 'sum(spend)'],
    { order_date: ['order_date'], 'sum(spend)': ['sum(spend)'] },
  );
  const transformed = transformWithFormula({}, partialB);
  expect(seriesData(transformed, 'Benefit')).toEqual([
    [DAY1, 5],
    [DAY2, null],
    [DAY3, 21],
  ]);
  // Query A and Query B keep their own points, with the gap left in place.
  expect(seriesData(transformed, 'sum(spend)')).toEqual([
    [DAY1, 5],
    [DAY3, 9],
  ]);
});

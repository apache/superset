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
  isPostProcessingBoxplot,
  PostProcessingBoxplot,
} from '@superset-ui/core';
import { DEFAULT_TITLE_FORM_DATA } from '../../src/constants';
import buildQuery from '../../src/BoxPlot/buildQuery';
import { BoxPlotQueryFormData } from '../../src/BoxPlot/types';

const formData: BoxPlotQueryFormData = {
  ...DEFAULT_TITLE_FORM_DATA,
  columns: [],
  datasource: '5__table',
  granularity_sqla: 'ds',
  groupby: ['bar'],
  metrics: ['foo'],
  time_grain_sqla: 'P1Y',
  viz_type: 'my_chart',
  whiskerOptions: 'Tukey',
  yAxisFormat: 'SMART_NUMBER',
};

test('BoxPlot buildQuery should build timeseries when series columns is empty', () => {
  const queryContext = buildQuery(formData);
  const [query] = queryContext.queries;
  expect(query.metrics).toEqual(['foo']);
  expect(query.columns).toEqual(['ds', 'bar']);
  expect(query.series_columns).toEqual(['bar']);
  const [rule] = query.post_processing || [];
  expect(isPostProcessingBoxplot(rule)).toEqual(true);
  expect((rule as PostProcessingBoxplot)?.options?.groupby).toEqual(['bar']);
});

test('BoxPlot buildQuery should build non-timeseries query object when columns is defined', () => {
  const queryContext = buildQuery({ ...formData, columns: ['qwerty'] });
  const [query] = queryContext.queries;
  expect(query.metrics).toEqual(['foo']);
  expect(query.columns).toEqual(['qwerty', 'bar']);
  expect(query.series_columns).toEqual(['bar']);
  const [rule] = query.post_processing || [];
  expect(isPostProcessingBoxplot(rule)).toEqual(true);
  expect((rule as PostProcessingBoxplot)?.options?.groupby).toEqual(['bar']);
});

test('BoxPlot buildQuery omits a saved semantic limit when there are no series columns', () => {
  const [semanticQuery] = buildQuery({
    ...formData,
    datasource: '5__semantic_view',
    granularity_sqla: undefined,
    groupby: [],
    series_limit: 2,
  }).queries;
  const [sqlQuery] = buildQuery({
    ...formData,
    granularity_sqla: undefined,
    groupby: [],
    series_limit: 2,
  }).queries;

  expect(semanticQuery.series_columns).toEqual([]);
  expect(semanticQuery.series_limit).toBe(0);
  expect(sqlQuery.series_limit).toBe(2);
});

test('BoxPlot buildQuery marks a grained semantic-view time column as a column reference', () => {
  const [query] = buildQuery({
    ...formData,
    datasource: '5__semantic_view',
    temporal_columns_lookup: { ds: true },
  }).queries;

  expect(query.columns).toEqual([
    {
      timeGrain: 'P1Y',
      columnType: 'BASE_AXIS',
      sqlExpression: 'ds',
      label: 'ds',
      expressionType: 'SQL',
      isColumnReference: true,
    },
    'bar',
  ]);
});

test('BoxPlot buildQuery marks a grained semantic-view distribute-across column', () => {
  const [query] = buildQuery({
    ...formData,
    columns: ['ds'],
    datasource: '5__semantic_view',
    granularity_sqla: undefined,
    temporal_columns_lookup: { ds: true },
  }).queries;

  expect(query.columns?.[0]).toMatchObject({
    sqlExpression: 'ds',
    timeGrain: 'P1Y',
    isColumnReference: true,
  });
});

test('BoxPlot buildQuery leaves a semantic-view column bare without a grain or temporal lookup', () => {
  const semantic = { ...formData, datasource: '5__semantic_view' };
  const [noGrain] = buildQuery({
    ...semantic,
    time_grain_sqla: undefined,
    temporal_columns_lookup: { ds: true },
  }).queries;
  const [notTemporal] = buildQuery({
    ...semantic,
    temporal_columns_lookup: { other: true },
  }).queries;

  expect(noGrain.columns).toEqual(['ds', 'bar']);
  expect(notTemporal.columns).toEqual(['ds', 'bar']);
});

test('BoxPlot buildQuery keeps the grained time column of an ordinary dataset unchanged', () => {
  const [query] = buildQuery({
    ...formData,
    temporal_columns_lookup: { ds: true },
  }).queries;

  expect(query.columns).toEqual([
    {
      timeGrain: 'P1Y',
      columnType: 'BASE_AXIS',
      sqlExpression: 'ds',
      label: 'ds',
      expressionType: 'SQL',
    },
    'bar',
  ]);
});

test('BoxPlot buildQuery ranks series by its limit metric without sorting by it', () => {
  // On a semantic view the host refuses an order key that is not one of the
  // query's metrics. Box Plot's "Series limit by" may name any metric, so it
  // must reach the server as the series limit metric, never as `orderby`.
  const [query] = buildQuery({
    ...formData,
    datasource: '5__semantic_view',
    series_limit: 5,
    series_limit_metric: 'baz',
  }).queries;

  expect(query.metrics).toEqual(['foo']);
  expect(query.series_limit_metric).toBe('baz');
  expect(query.orderby ?? []).toEqual([]);
});

test('Box Plot query forwards raw violin settings as numeric density options', () => {
  const queryContext = buildQuery({
    ...DEFAULT_TITLE_FORM_DATA,
    datasource: '5__table',
    viz_type: 'my_chart',
    columns: ['year'],
    groupby: ['region'],
    metrics: ['population'],
    whiskerOptions: 'Tukey',
    distribution_style: 'violin',
    density_bandwidth: '1.3',
    show_inner_box: false,
  });

  expect(queryContext.queries[0].post_processing).toEqual([
    {
      operation: 'boxplot',
      options: {
        groupby: ['region'],
        metrics: ['population'],
        whisker_type: 'tukey',
        percentiles: undefined,
        density_points: 100,
        density_bandwidth: 1.3,
      },
    },
  ]);
});

const precomputed = {
  datasource: '5__table',
  viz_type: 'box_plot',
  stats_input: 'precomputed',
  groupby: ['team'],
  metrics: ['stale'],
  columns: ['stale_ds'],
  whiskerOptions: 'Tukey',
  series_limit: 5,
  lower_whisker_column: 'lo',
  q1_column: 'q1',
  median_column: 'med',
  q3_column: 'q3',
  upper_whisker_column: 'hi',
  outliers_column: 'outs',
} as unknown as BoxPlotQueryFormData;

test('BoxPlot buildQuery precomputed mode selects the mapped columns without aggregating', () => {
  const [query] = buildQuery(precomputed).queries;
  expect(query.columns).toEqual([
    'team',
    'lo',
    'q1',
    'med',
    'q3',
    'hi',
    'outs',
  ]);
  expect(query.metrics).toBeUndefined();
  expect(query.post_processing).toEqual([]);
  expect(query.series_columns).toBeUndefined();
  expect(query.series_limit).toBe(0);
  expect(query.orderby).toEqual([['team', true]]);
});

test('BoxPlot buildQuery precomputed mode sorts by every Dimension, ascending', () => {
  const [query] = buildQuery({
    ...precomputed,
    groupby: ['team', 'region'],
  } as unknown as BoxPlotQueryFormData).queries;
  expect(query.orderby).toEqual([
    ['team', true],
    ['region', true],
  ]);
});

test('BoxPlot buildQuery precomputed mode sorts an adhoc Dimension by its label, not as a metric', () => {
  const adhoc = {
    label: 'upper_team',
    sqlExpression: 'upper(team)',
    expressionType: 'SQL',
  };
  const [query] = buildQuery({
    ...precomputed,
    groupby: [adhoc, 'region'],
  } as unknown as BoxPlotQueryFormData).queries;
  expect(query.columns?.slice(0, 2)).toEqual([adhoc, 'region']);
  expect(query.orderby).toEqual([
    ['upper_team', true],
    ['region', true],
  ]);
});

test('BoxPlot buildQuery precomputed mode keeps the calculated query when the mode is not set', () => {
  const [query] = buildQuery({
    ...precomputed,
    stats_input: undefined,
  } as unknown as BoxPlotQueryFormData).queries;
  expect(query.metrics).toEqual(['stale']);
  expect(query.post_processing?.length).toBe(1);
});

test('BoxPlot buildQuery precomputed mode selects a column mapped to two statistics once', () => {
  const [query] = buildQuery({
    ...precomputed,
    lower_whisker_column: 'q1',
  } as unknown as BoxPlotQueryFormData).queries;
  expect(query.columns).toEqual(['team', 'q1', 'med', 'q3', 'hi', 'outs']);
});

test('BoxPlot buildQuery selects separately saved mappings of the same adhoc column once', () => {
  const q1 = {
    label: 'q1',
    expressionType: 'SQL',
    sqlExpression: 'q1 * 1.0',
  };
  const savedFormData = JSON.stringify({
    ...precomputed,
    lower_whisker_column: q1,
    q1_column: q1,
  });
  const [query] = buildQuery(JSON.parse(savedFormData)).queries;

  expect(query.columns).toEqual(['team', q1, 'med', 'q3', 'hi', 'outs']);
});

test('BoxPlot keeps different expressions with the same label for query validation', () => {
  const lo = { expressionType: 'SQL', sqlExpression: 'lo', label: 'shared' };
  const q1 = { ...lo, sqlExpression: 'q1' };
  const [query] = buildQuery({
    ...precomputed,
    lower_whisker_column: lo,
    q1_column: q1,
  }).queries;

  expect(query.columns).toEqual(['team', lo, q1, 'med', 'q3', 'hi', 'outs']);
});

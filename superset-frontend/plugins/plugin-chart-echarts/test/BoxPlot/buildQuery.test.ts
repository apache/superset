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

describe('BoxPlot buildQuery', () => {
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

  test('should build timeseries when series columns is empty', () => {
    const queryContext = buildQuery(formData);
    const [query] = queryContext.queries;
    expect(query.metrics).toEqual(['foo']);
    expect(query.columns).toEqual(['ds', 'bar']);
    expect(query.series_columns).toEqual(['bar']);
    const [rule] = query.post_processing || [];
    expect(isPostProcessingBoxplot(rule)).toEqual(true);
    expect((rule as PostProcessingBoxplot)?.options?.groupby).toEqual(['bar']);
  });

  test('should build non-timeseries query object when columns is defined', () => {
    const queryContext = buildQuery({ ...formData, columns: ['qwerty'] });
    const [query] = queryContext.queries;
    expect(query.metrics).toEqual(['foo']);
    expect(query.columns).toEqual(['qwerty', 'bar']);
    expect(query.series_columns).toEqual(['bar']);
    const [rule] = query.post_processing || [];
    expect(isPostProcessingBoxplot(rule)).toEqual(true);
    expect((rule as PostProcessingBoxplot)?.options?.groupby).toEqual(['bar']);
  });

  test('omits a saved semantic limit when there are no series columns', () => {
    const semanticQuery = buildQuery({
      ...formData,
      datasource: '5__semantic_view',
      granularity_sqla: undefined,
      groupby: [],
      series_limit: 2,
    }).queries[0];
    const sqlQuery = buildQuery({
      ...formData,
      granularity_sqla: undefined,
      groupby: [],
      series_limit: 2,
    }).queries[0];

    expect(semanticQuery.series_columns).toEqual([]);
    expect(semanticQuery.series_limit).toBe(0);
    expect(sqlQuery.series_limit).toBe(2);
  });

  test('ranks series by its limit metric without sorting by it', () => {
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

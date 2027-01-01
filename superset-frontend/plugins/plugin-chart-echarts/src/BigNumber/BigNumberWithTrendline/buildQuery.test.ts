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
import { QueryFormData } from '@superset-ui/core';
import buildQuery from './buildQuery';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  getXAxisColumn: jest.fn(() => 'order_date'),
  isXAxisSet: jest.fn(() => true),
}));

jest.mock('@superset-ui/chart-controls', () => ({
  pivotOperator: jest.fn(() => ({ operation: 'pivot' })),
  aggregationOperator: jest.fn(formData => {
    if (formData.aggregation === 'LAST_VALUE' || !formData.aggregation) {
      return undefined;
    }
    return {
      operation: 'aggregation',
      options: { operator: formData.aggregation },
    };
  }),
  flattenOperator: jest.fn(() => ({ operation: 'flatten' })),
  resampleOperator: jest.fn(() => ({ operation: 'resample' })),
  rollingWindowOperator: jest.fn(() => ({ operation: 'rolling' })),
}));

const baseFormData: QueryFormData = {
  datasource: '1__table',
  viz_type: 'big_number',
  metric: 'custom_metric',
  aggregation: null,
};

test('BigNumberWithTrendline buildQuery creates raw metric query when aggregation is "raw"', () => {
  const queryContext = buildQuery({ ...baseFormData, aggregation: 'raw' });
  const [, bigNumberQuery] = queryContext.queries;

  expect(bigNumberQuery.post_processing).toEqual([]);
  expect(bigNumberQuery.is_timeseries).toBe(false);
  expect(bigNumberQuery.columns).toEqual([]);
});

test('BigNumberWithTrendline buildQuery returns single query for aggregation methods that can be computed client-side', () => {
  const queryContext = buildQuery({ ...baseFormData, aggregation: 'sum' });

  expect(queryContext.queries.length).toBe(1);
  expect(queryContext.queries[0].post_processing).toEqual([
    { operation: 'pivot' },
    { operation: 'resample' },
    { operation: 'rolling' },
    { operation: 'flatten' },
  ]);
});

test('BigNumberWithTrendline buildQuery returns single query for LAST_VALUE aggregation', () => {
  const queryContext = buildQuery({
    ...baseFormData,
    aggregation: 'LAST_VALUE',
  });

  expect(queryContext.queries.length).toBe(1);
  expect(queryContext.queries[0].post_processing).toEqual([
    { operation: 'pivot' },
    { operation: 'resample' },
    { operation: 'rolling' },
    { operation: 'flatten' },
  ]);
});

test('BigNumberWithTrendline buildQuery returns two queries only for raw aggregation', () => {
  const queryContext = buildQuery({ ...baseFormData, aggregation: 'raw' });
  expect(queryContext.queries.length).toBe(2);

  const queryContextLastValue = buildQuery({
    ...baseFormData,
    aggregation: 'LAST_VALUE',
  });
  expect(queryContextLastValue.queries.length).toBe(1);

  const queryContextSum = buildQuery({ ...baseFormData, aggregation: 'sum' });
  expect(queryContextSum.queries.length).toBe(1);
});

test('BigNumberWithTrendline buildQuery leaves the unfinished period out of the overall value too', () => {
  const { queries } = buildQuery({
    ...baseFormData,
    aggregation: 'raw',
    x_axis: 'order_date',
    time_grain_sqla: 'P1M',
    exclude_incomplete_period: true,
  } as QueryFormData);

  expect(queries[0].extras).toMatchObject({
    time_grain_sqla: 'P1M',
    exclude_incomplete_period: true,
  });
  expect(queries[0].extras).not.toHaveProperty('incomplete_period_column');
  expect(queries[1].extras).toMatchObject({
    time_grain_sqla: 'P1M',
    exclude_incomplete_period: true,
    incomplete_period_column: 'order_date',
  });
});

test('BigNumberWithTrendline buildQuery names no column when the unfinished period is kept', () => {
  const { queries } = buildQuery({
    ...baseFormData,
    aggregation: 'raw',
    x_axis: 'order_date',
  } as QueryFormData);

  expect(queries[1].extras).not.toHaveProperty('exclude_incomplete_period');
  expect(queries[1].extras).not.toHaveProperty('incomplete_period_column');
});

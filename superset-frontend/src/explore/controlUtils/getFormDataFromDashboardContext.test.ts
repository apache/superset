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

import { ensureIsArray, JsonObject, VizType } from '@superset-ui/core';
import { getExploreFormData } from 'spec/fixtures/mockExploreFormData';
import { getDashboardFormData } from 'spec/fixtures/mockDashboardFormData';
import type { ExploreTimeScope } from 'src/explore/types';
import { getFormDataWithDashboardContext } from './getFormDataWithDashboardContext';

const getExpectedResultFormData = (overrides: JsonObject = {}) => ({
  adhoc_filters: [
    {
      clause: 'WHERE',
      expressionType: 'SIMPLE',
      operator: 'IN',
      subject: 'gender',
      comparator: ['boys'],
      filterOptionName: '123',
    },
    {
      clause: 'WHERE' as const,
      expressionType: 'SQL' as const,
      operator: null,
      subject: null,
      comparator: null,
      sqlExpression: "name = 'John'",
      filterOptionName: '456',
    },
    {
      clause: 'WHERE' as const,
      expressionType: 'SQL' as const,
      operator: null,
      subject: null,
      comparator: null,
      sqlExpression: "city = 'Warsaw'",
      filterOptionName: '567',
    },
    {
      clause: 'WHERE',
      expressionType: 'SIMPLE',
      operator: 'TEMPORAL_RANGE',
      subject: 'ds',
      comparator: 'Last month',
      filterOptionName: expect.any(String),
      isExtra: true,
    },
    {
      clause: 'WHERE',
      expressionType: 'SIMPLE',
      operator: 'IN',
      operatorId: 'IN',
      subject: 'name',
      comparator: ['Aaron'],
      isExtra: true,
      filterOptionName: expect.any(String),
    },
    {
      clause: 'WHERE',
      expressionType: 'SIMPLE',
      operator: '<=',
      operatorId: 'LESS_THAN_OR_EQUAL',
      subject: 'num_boys',
      comparator: 10000,
      isExtra: true,
      filterOptionName: expect.any(String),
    },
    {
      clause: 'WHERE',
      expressionType: 'SQL',
      sqlExpression: `(totally viable sql expression) IN ('Value1', 'Value2')`,
      filterOptionName: expect.any(String),
      isExtra: true,
    },
  ],
  adhoc_filters_b: [
    {
      clause: 'WHERE' as const,
      expressionType: 'SQL' as const,
      operator: null,
      subject: null,
      comparator: null,
      sqlExpression: "country = 'Poland'",
      filterOptionName: expect.any(String),
    },
    {
      clause: 'WHERE',
      expressionType: 'SIMPLE',
      operator: 'IN',
      operatorId: 'IN',
      subject: 'name',
      comparator: ['Aaron'],
      isExtra: true,
      filterOptionName: expect.any(String),
    },
    {
      clause: 'WHERE',
      expressionType: 'SIMPLE',
      operator: '<=',
      operatorId: 'LESS_THAN_OR_EQUAL',
      subject: 'num_boys',
      comparator: 10000,
      isExtra: true,
      filterOptionName: expect.any(String),
    },
    {
      clause: 'WHERE',
      expressionType: 'SQL',
      sqlExpression: `(totally viable sql expression) IN ('Value1', 'Value2')`,
      filterOptionName: expect.any(String),
      isExtra: true,
    },
  ],
  applied_time_extras: {
    __time_grain: 'P1D',
    __time_col: 'ds',
  },
  color_scheme: 'd3Category20b',
  datasource: '2__table',
  granularity_sqla: 'ds',
  groupby: ['gender'],
  metric: {
    aggregate: 'SUM',
    column: {
      column_name: 'num',
      type: 'BIGINT',
    },
    expressionType: 'SIMPLE',
    label: 'Births',
  },
  slice_id: 46,
  time_range: 'Last month',
  viz_type: VizType.Pie,
  label_colors: {
    Girls: '#FF69B4',
    Boys: '#ADD8E6',
    girl: '#FF69B4',
    boy: '#ADD8E6',
  },
  shared_label_colors: ['boy', 'girl'],
  own_color_scheme: 'supersetColors',
  dashboard_color_scheme: 'd3Category20b',
  extra_filters: [
    {
      col: '__time_range',
      op: '==',
      val: 'No filter',
    },
    {
      col: '__time_grain',
      op: '==',
      val: 'P1D',
    },
    {
      col: '__time_col',
      op: '==',
      val: 'ds',
    },
  ],
  extra_form_data: {
    filters: [
      {
        col: 'name',
        op: 'IN',
        val: ['Aaron'],
      },
      {
        col: 'num_boys',
        op: '<=',
        val: 10000,
      },
      {
        col: {
          expressionType: 'SQL',
          label: 'My column',
          sqlExpression: 'totally viable sql expression',
        },
        op: 'IN',
        val: ['Value1', 'Value2'],
      },
    ],
    granularity_sqla: 'ds',
    time_range: 'Last month',
    time_grain_sqla: 'PT1S',
  },
  dashboardId: 2,
  time_grain_sqla: 'PT1S',
  granularity: 'ds',
  extras: {
    time_grain_sqla: 'PT1S',
  },
  ...overrides,
});

test('merges dashboard context form data with explore form data', () => {
  const fullFormData = getFormDataWithDashboardContext(
    getExploreFormData(),
    getDashboardFormData(),
  );
  expect(fullFormData).toEqual(getExpectedResultFormData());
});

test.each(['legacy', 'native'])(
  'dashboard %s filters retain custom SQL string literal types',
  source => {
    const filters = ['', '00123'].map(val => ({
      col: {
        expressionType: 'SQL',
        sqlExpression: 'CAST(category AS TEXT)',
        label: 'category',
      },
      op: '==',
      val,
    }));
    const dashboard =
      source === 'legacy'
        ? { extra_filters: filters }
        : { extra_form_data: { filters } };
    const result = getFormDataWithDashboardContext(
      getExploreFormData({ adhoc_filters: [] }),
      dashboard,
    );
    expect(result.adhoc_filters).toEqual([
      expect.objectContaining({
        expressionType: 'SQL',
        sqlExpression: "(CAST(category AS TEXT)) = ''",
        isExtra: true,
      }),
      expect.objectContaining({
        expressionType: 'SQL',
        sqlExpression: "(CAST(category AS TEXT)) = '00123'",
        isExtra: true,
      }),
    ]);
  },
);

test.each(['legacy', 'native'])(
  'dashboard %s filters keep stringified numeric custom SQL dimensions bare',
  source => {
    const filters = [
      {
        col: {
          expressionType: 'SQL',
          sqlExpression: 'EXTRACT(YEAR FROM order_date)',
          label: 'year',
        },
        op: 'IN',
        val: ['2024'],
      },
    ];
    const dashboard =
      source === 'legacy'
        ? { extra_filters: filters }
        : { extra_form_data: { filters } };
    const result = getFormDataWithDashboardContext(
      getExploreFormData({ adhoc_filters: [] }),
      dashboard,
    );
    expect(result.adhoc_filters).toEqual([
      expect.objectContaining({
        expressionType: 'SQL',
        sqlExpression: '(EXTRACT(YEAR FROM order_date)) IN (2024)',
        isExtra: true,
      }),
    ]);
  },
);

const knownScope = (
  overrides: Partial<ExploreTimeScope> = {},
): ExploreTimeScope => ({
  known: true,
  columns: ['created_at', 'ds'],
  time_column: null,
  axis_time_column: 'created_at',
  ...overrides,
});

const temporalFilter = (subject: string, comparator: string) => ({
  clause: 'WHERE' as const,
  expressionType: 'SIMPLE' as const,
  operator: 'TEMPORAL_RANGE' as const,
  subject,
  comparator,
});

const comparators = (formData: JsonObject) =>
  ensureIsArray(formData.adhoc_filters).map(
    (filter: { subject: string; comparator: string }) => [
      filter.subject,
      filter.comparator,
    ],
  );

const withDashboardRange = (
  adhocFilters: ReturnType<typeof temporalFilter>[],
  timeScope: ExploreTimeScope | undefined,
  extraFormData: JsonObject = { time_range: 'Last week' },
) =>
  getFormDataWithDashboardContext(
    getExploreFormData({ adhoc_filters: adhocFilters }),
    { extra_form_data: extraFormData },
    undefined,
    timeScope,
  );

test('the dashboard time range lands on the time columns only (M37)', () => {
  const result = withDashboardRange(
    [
      temporalFilter('ds', 'No filter'),
      temporalFilter('updated_at', '2000-01-01 : 2001-01-01'),
    ],
    knownScope(),
  );
  expect(comparators(result)).toEqual([
    ['ds', 'Last week'],
    ['updated_at', '2000-01-01 : 2001-01-01'],
  ]);
});

test('without the time scope every time range filter takes the range', () => {
  const result = withDashboardRange(
    [
      temporalFilter('ds', 'No filter'),
      temporalFilter('updated_at', '2000-01-01 : 2001-01-01'),
    ],
    undefined,
  );
  expect(comparators(result)).toEqual([
    ['ds', 'Last week'],
    ['updated_at', 'Last week'],
  ]);
});

test('an unknown time scope applies the range to every time filter', () => {
  // e.g. an UPPER(country) x-axis or a declined x-axis filter
  const result = withDashboardRange(
    [
      temporalFilter('ds', 'No filter'),
      temporalFilter('created_at', '2000-01-01 : 2001-01-01'),
    ],
    knownScope({
      known: false,
      columns: ['x', 'UPPER(country)', 'ds'],
      axis_time_column: null,
    }),
  );
  expect(comparators(result)).toEqual([
    ['ds', 'Last week'],
    ['created_at', 'Last week'],
  ]);
});

test('a readable Custom SQL x-axis takes the range on the column it reads', () => {
  const result = withDashboardRange(
    [
      temporalFilter('ds', 'No filter'),
      temporalFilter('created_at', '2000-01-01 : 2001-01-01'),
      temporalFilter('updated_at', '2000-01-01 : 2001-01-01'),
    ],
    knownScope({
      columns: ['x', 'DATE(created_at)', 'created_at', 'ds'],
      axis_time_column: null,
    }),
  );
  expect(comparators(result)).toEqual([
    ['ds', 'Last week'],
    ['created_at', 'Last week'],
    ['updated_at', '2000-01-01 : 2001-01-01'],
  ]);
});

test('a cross-filtered column takes the clicked bucket', () => {
  const bucket = '2004-03-01T00:00:00 : 2004-04-01T00:00:00';
  const result = withDashboardRange(
    [
      temporalFilter('updated_at', '2000-01-01 : 2001-01-01'),
      temporalFilter('created_at', 'Last year'),
    ],
    knownScope(),
    {
      time_range: bucket,
      filters: [{ col: 'updated_at', op: 'TEMPORAL_RANGE', val: bucket }],
    },
  );
  expect(comparators(result)).toEqual([
    ['updated_at', bucket],
    ['created_at', bucket],
    ['updated_at', bucket],
  ]);
});

test('a Time Column override takes the time filter it replaces', () => {
  const result = withDashboardRange(
    [temporalFilter('updated_at', '2000-01-01 : 2001-01-01')],
    knownScope({ known: false, columns: ['ds'], axis_time_column: null }),
    { time_range: 'Last week', granularity_sqla: 'created_at' },
  );
  expect(comparators(result)).toEqual([['updated_at', 'Last week']]);
});

test('an MCP chart time filter subject is a time column', () => {
  const result = withDashboardRange(
    [
      temporalFilter('updated_at', 'No filter'),
      temporalFilter('created_at', '2000-01-01 : 2001-01-01'),
    ],
    knownScope({
      columns: ['country', 'ds'],
      time_column: 'updated_at',
      axis_time_column: null,
    }),
  );
  expect(comparators(result)).toEqual([
    ['updated_at', 'Last week'],
    ['created_at', '2000-01-01 : 2001-01-01'],
  ]);
});

const comparatorsOf = (filters: unknown) =>
  ensureIsArray(filters).map(
    (filter: { subject: string; comparator: string }) => [
      filter.subject,
      filter.comparator,
    ],
  );

test('a Mixed Timeseries query B takes the range with its own scope', () => {
  // Query A declined its x-axis filter, query B filters the x-axis.
  const result = getFormDataWithDashboardContext(
    getExploreFormData({
      viz_type: 'mixed_timeseries',
      adhoc_filters: [temporalFilter('updated_at', '2000-01-01 : 2001-01-01')],
      adhoc_filters_b: [
        temporalFilter('created_at', 'No filter'),
        temporalFilter('updated_at', '2000-01-01 : 2001-01-01'),
      ],
    }),
    { extra_form_data: { time_range: 'Last week' } },
    undefined,
    knownScope({ known: false, secondary: knownScope() }),
  );
  expect(comparatorsOf(result.adhoc_filters)).toEqual([
    ['updated_at', 'Last week'],
  ]);
  expect(comparatorsOf((result as JsonObject).adhoc_filters_b)).toEqual([
    ['created_at', 'Last week'],
    ['updated_at', '2000-01-01 : 2001-01-01'],
  ]);
});

test('a Time Column override replaces each query its own time filter', () => {
  const scope = knownScope({
    known: false,
    columns: ['ds'],
    axis_time_column: null,
  });
  const result = getFormDataWithDashboardContext(
    getExploreFormData({
      viz_type: 'mixed_timeseries',
      adhoc_filters: [temporalFilter('updated_at', '2000-01-01 : 2001-01-01')],
      adhoc_filters_b: [
        temporalFilter('created_at', '2002-01-01 : 2003-01-01'),
        temporalFilter('updated_at', '2000-01-01 : 2001-01-01'),
      ],
    }),
    {
      extra_form_data: {
        time_range: 'Last week',
        granularity_sqla: 'created_at',
      },
    },
    undefined,
    { ...scope, secondary: scope },
  );
  // Query A has no created_at filter: the override replaces its first one.
  expect(comparatorsOf(result.adhoc_filters)).toEqual([
    ['updated_at', 'Last week'],
  ]);
  // Query B filters created_at: the override replaces that one only.
  expect(comparatorsOf((result as JsonObject).adhoc_filters_b)).toEqual([
    ['created_at', 'Last week'],
    ['updated_at', '2000-01-01 : 2001-01-01'],
  ]);
});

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

const timeScopeDataset = {
  main_dttm_col: 'ds',
  columns: [
    { column_name: 'ds', is_dttm: true },
    { column_name: 'created_at', is_dttm: true },
    { column_name: 'updated_at', is_dttm: true },
  ],
};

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

test('the dashboard time range lands on the time columns only (M37)', () => {
  const result = getFormDataWithDashboardContext(
    getExploreFormData({
      x_axis: 'created_at',
      granularity_sqla: undefined,
      adhoc_filters: [
        temporalFilter('ds', 'No filter'),
        temporalFilter('updated_at', '2000-01-01 : 2001-01-01'),
      ],
    }),
    { extra_form_data: { time_range: 'Last week' } },
    undefined,
    timeScopeDataset,
  );
  expect(comparators(result)).toEqual([
    ['ds', 'Last week'],
    ['updated_at', '2000-01-01 : 2001-01-01'],
  ]);
});

test('without the dataset every time range filter takes the range', () => {
  const result = getFormDataWithDashboardContext(
    getExploreFormData({
      x_axis: 'created_at',
      granularity_sqla: undefined,
      adhoc_filters: [
        temporalFilter('ds', 'No filter'),
        temporalFilter('updated_at', '2000-01-01 : 2001-01-01'),
      ],
    }),
    { extra_form_data: { time_range: 'Last week' } },
  );
  expect(comparators(result)).toEqual([
    ['ds', 'Last week'],
    ['updated_at', 'Last week'],
  ]);
});

test('a declined x-axis leaves the time columns unknown, as before', () => {
  const result = getFormDataWithDashboardContext(
    getExploreFormData({
      x_axis: 'created_at',
      x_axis_time_filter_declined: 'created_at',
      granularity_sqla: undefined,
      adhoc_filters: [temporalFilter('updated_at', '2000-01-01 : 2001-01-01')],
    }),
    { extra_form_data: { time_range: 'Last week' } },
    undefined,
    timeScopeDataset,
  );
  expect(comparators(result)).toEqual([['updated_at', 'Last week']]);
});

test('a cross-filtered column takes the clicked bucket', () => {
  const bucket = '2004-03-01T00:00:00 : 2004-04-01T00:00:00';
  const result = getFormDataWithDashboardContext(
    getExploreFormData({
      x_axis: 'created_at',
      granularity_sqla: undefined,
      adhoc_filters: [
        temporalFilter('updated_at', '2000-01-01 : 2001-01-01'),
        temporalFilter('created_at', 'Last year'),
      ],
    }),
    {
      extra_form_data: {
        time_range: bucket,
        filters: [{ col: 'updated_at', op: 'TEMPORAL_RANGE', val: bucket }],
      },
    },
    undefined,
    timeScopeDataset,
  );
  expect(comparators(result)).toEqual([
    ['updated_at', bucket],
    ['created_at', bucket],
    ['updated_at', bucket],
  ]);
});

test('a Custom SQL x-axis leaves the column it reads to the backend', () => {
  const result = getFormDataWithDashboardContext(
    getExploreFormData({
      x_axis: {
        expressionType: 'SQL',
        sqlExpression: 'DATE(created_at)',
        label: 'day',
      },
      granularity_sqla: undefined,
      adhoc_filters: [
        temporalFilter('ds', 'No filter'),
        temporalFilter('created_at', '2000-01-01 : 2001-01-01'),
      ],
    }),
    { extra_form_data: { time_range: 'Last week' } },
    undefined,
    timeScopeDataset,
  );
  expect(comparators(result)).toEqual([
    ['ds', 'Last week'],
    ['created_at', '2000-01-01 : 2001-01-01'],
  ]);
});

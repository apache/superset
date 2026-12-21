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
  ChartProps,
  ChartDataResponseResult,
  Column,
  SqlaFormData,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { supersetTheme } from '@apache-superset/core/theme';
import type { XAxisComponentOption } from 'echarts';
import transformProps from '../../../src/Timeseries/transformProps';
import { DEFAULT_FORM_DATA } from '../../../src/Timeseries/constants';
import { EchartsTimeseriesSeriesType } from '../../../src/Timeseries/types';
import { EchartsTimeseriesChartProps } from '../../../src/types';

// The dataset declares the time column even when query metadata is incomplete.
const DEFAULT_DATASOURCE_COLUMNS: Column[] = [
  {
    column_name: 'count',
    is_dttm: false,
    type_generic: GenericDataType.Numeric,
  },
  {
    column_name: '__timestamp',
    is_dttm: true,
    type_generic: GenericDataType.Temporal,
  },
];

const BASE_FORM_DATA: SqlaFormData = {
  ...DEFAULT_FORM_DATA,
  colorScheme: 'bnbColors',
  datasource: '3__table',
  granularity_sqla: '__timestamp',
  time_grain_sqla: 'PT1H',
  metric: ['count'],
  groupby: [],
  viz_type: 'echarts_timeseries_bar',
  seriesType: EchartsTimeseriesSeriesType.Bar,
  orientation: 'vertical',
};

function buildOptions(
  width: number,
  data: Record<string, unknown>[],
  overrides: Partial<ChartDataResponseResult> = {},
  formDataOverrides: Partial<SqlaFormData> = {},
  height = 400,
  datasourceColumns: Column[] = DEFAULT_DATASOURCE_COLUMNS,
) {
  const chartProps = new ChartProps({
    width,
    height,
    queriesData: [
      {
        data,
        colnames: ['count', '__timestamp'],
        coltypes: [GenericDataType.Numeric, GenericDataType.Temporal],
        ...overrides,
      },
    ],
    formData: { ...BASE_FORM_DATA, ...formDataOverrides },
    theme: supersetTheme,
    datasource: { columns: datasourceColumns },
  });

  return transformProps(chartProps as EchartsTimeseriesChartProps)
    .echartOptions;
}

function xAxisType(xAxis: unknown): unknown {
  if (
    typeof xAxis !== 'object' ||
    xAxis === null ||
    Array.isArray(xAxis) ||
    !('type' in xAxis)
  ) {
    throw new Error(
      `expected a single xAxis option object with a "type" property, got: ${JSON.stringify(xAxis)}`,
    );
  }
  return (xAxis as XAxisComponentOption).type;
}

const sparseTimestamps = [
  Date.UTC(2024, 0, 1, 1, 0, 0),
  Date.UTC(2024, 0, 1, 23, 0, 0),
];
const data = sparseTimestamps.map(__timestamp => ({ count: 1, __timestamp }));

test('uses the dataset time column when the query omits its coltype', () => {
  const { xAxis } = buildOptions(800, data, {
    coltypes: [GenericDataType.Numeric],
  });
  expect(xAxisType(xAxis)).toBe('time');
});

test('uses the dataset time column when coltypes contain raw SQL types', () => {
  // Raw type strings cannot supply the normalized chart axis type.
  const { xAxis } = buildOptions(800, data, {
    coltypes: ['BIGINT', 'TIMESTAMP'] as unknown as GenericDataType[],
  });
  expect(xAxisType(xAxis)).toBe('time');
});

test('a dashboard grain leaves a numeric Bar axis categorical when its coltype is missing', () => {
  const priceDatasourceColumns: Column[] = [
    {
      column_name: 'price',
      is_dttm: false,
      type_generic: GenericDataType.Numeric,
    },
    {
      column_name: 'order_date',
      is_dttm: true,
      type_generic: GenericDataType.Temporal,
    },
  ];
  const { xAxis } = buildOptions(
    800,
    [
      { count: 1, price: 10 },
      { count: 1, price: 20 },
    ],
    {
      colnames: ['count', 'price'],
      // Omit the price type so dataset metadata drives the fallback.
      coltypes: [GenericDataType.Numeric],
    },
    {
      x_axis: 'price',
      granularity_sqla: 'order_date',
      extraFormData: { time_grain_sqla: 'PT1H' },
    },
    400,
    priceDatasourceColumns,
  );
  expect(xAxisType(xAxis)).toBe('category');
});

test('a selected ad hoc x-axis takes precedence over the legacy time column', () => {
  const { xAxis } = buildOptions(
    800,
    [
      { count: 1, double_price: 10 },
      { count: 1, double_price: 20 },
    ],
    {
      colnames: ['count', 'double_price'],
      coltypes: [GenericDataType.Numeric],
    },
    {
      x_axis: {
        label: 'double_price',
        sqlExpression: 'price * 2',
        expressionType: 'SQL',
      } as unknown as string,
      granularity_sqla: 'order_date',
      extraFormData: { time_grain_sqla: 'PT1H' },
    },
    400,
    [
      {
        column_name: 'count',
        is_dttm: false,
        type_generic: GenericDataType.Numeric,
      },
      // The expression has no dataset column, but the legacy fallback does.
      {
        column_name: 'order_date',
        is_dttm: true,
        type_generic: GenericDataType.Temporal,
      },
    ],
  );
  expect(xAxisType(xAxis)).toBe('category');
});

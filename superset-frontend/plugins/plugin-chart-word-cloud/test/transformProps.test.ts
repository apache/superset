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
import { supersetTheme } from '@apache-superset/core/theme';
import { ChartProps } from '@superset-ui/core';
import transformProps from '../src/plugin/transformProps';

const data = [
  { name: 'alpha', count: 10 },
  { name: 'beta', count: 4 },
];

const buildChartProps = (formData: Record<string, unknown>) =>
  new ChartProps({
    width: 800,
    height: 600,
    theme: supersetTheme,
    hooks: {},
    datasource: {},
    formData: {
      datasource: '1__table',
      vizType: 'word_cloud',
      series: 'name',
      metric: 'count',
      rotation: 'square',
      colorScheme: 'supersetColors',
      sizeFrom: 10,
      sizeTo: 70,
      sliceId: 7,
      ...formData,
    },
    queriesData: [{ data }],
  });

test('maps form data to word cloud props and encoding', () => {
  expect(transformProps(buildChartProps({}))).toEqual({
    data,
    encoding: {
      color: {
        field: 'name',
        scale: { scheme: 'supersetColors' },
        type: 'nominal',
      },
      fontSize: {
        field: 'count',
        scale: { range: [10, 70], zero: true },
        type: 'quantitative',
      },
      text: { field: 'name' },
    },
    height: 600,
    rotation: 'square',
    width: 800,
    sliceId: 7,
    colorScheme: 'supersetColors',
  });
});

test('uses the label of an adhoc metric for the font size field', () => {
  const { encoding } = transformProps(
    buildChartProps({
      metric: { label: 'SUM(count)', expressionType: 'SQL', sqlExpression: '' },
    }),
  );

  expect(encoding?.fontSize?.field).toBe('SUM(count)');
});

test('defaults the minimum font size to 0', () => {
  const { encoding } = transformProps(buildChartProps({ sizeFrom: undefined }));

  expect(encoding?.fontSize?.scale?.range).toEqual([0, 70]);
});

test('leaves font size unencoded without a metric', () => {
  const { encoding } = transformProps(buildChartProps({ metric: undefined }));

  expect(encoding?.fontSize).toBeUndefined();
});

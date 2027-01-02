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
import { DTTM_ALIAS, QueryObject, SqlaFormData } from '@superset-ui/core';
import { linearTrendOperator } from '@superset-ui/chart-controls';

const formData: SqlaFormData = {
  metrics: ['count(*)'],
  time_grain_sqla: 'P1Y',
  datasource: 'foo',
  viz_type: 'line',
  show_linear_trend: true,
};
const queryObject: QueryObject = { metrics: ['count(*)'] };

test('linearTrendOperator should be skipped when the trend line is off', () => {
  expect(
    linearTrendOperator(
      { ...formData, x_axis: 'ds', show_linear_trend: false },
      queryObject,
    ),
  ).toBeUndefined();
  expect(
    linearTrendOperator({ ...formData, x_axis: undefined }, queryObject),
  ).toBeUndefined();
});

test.each([
  ['a column', { x_axis: 'ds' }, 'ds'],
  [
    'custom SQL',
    {
      x_axis: {
        label: 'my day',
        sqlExpression: 'date(ds)',
        expressionType: 'SQL' as const,
      },
    },
    'my day',
  ],
  ['the time column', { granularity_sqla: 'ds' }, DTTM_ALIAS],
])('linearTrendOperator should fit over %s', (_, axis, index) => {
  expect(linearTrendOperator({ ...formData, ...axis }, queryObject)).toEqual({
    operation: 'linear_trend',
    options: { index },
  });
});

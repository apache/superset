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
import { ChartProps } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import transformProps from '../src/transformProps';

// Built with the snake_case keys the controls save, so these tests cover the
// camelCase conversion that ChartProps applies.
const getProps = (formData: Record<string, unknown> = {}) =>
  transformProps(
    new ChartProps({
      formData: { viz_type: 'horizon', metrics: ['count'], ...formData },
      width: 800,
      height: 600,
      queriesData: [{ data: [{ __timestamp: 1704067200000, count: 1 }] }],
      theme: supersetTheme,
    }),
  );

test('applies the value domain control', () => {
  expect(getProps({ horizon_color_scale: 'change' })).toHaveProperty(
    'colorScale',
    'change',
  );
});

test('leaves the value domain to the chart default when it is not set', () => {
  expect(getProps()).not.toHaveProperty('colorScale');
});

test('applies the series height control as a number', () => {
  expect(getProps({ series_height: '50' }).seriesHeight).toBe(50);
});

test('falls back to a series height of 20 when it is not set', () => {
  expect(getProps().seriesHeight).toBe(20);
});

test('falls back to a series height of 20 when it is not a number', () => {
  expect(getProps({ series_height: 'auto' }).seriesHeight).toBe(20);
});

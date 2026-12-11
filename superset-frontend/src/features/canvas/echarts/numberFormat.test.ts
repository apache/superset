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
import { formattedLabelTemplate, formatValue } from './numberFormat';

test('rounds a number and leaves anything else as it reads', () => {
  expect(formatValue(226243.46999999997)).toBe('226k');
  expect(formatValue(1110916.5199999993)).toBe('1.11M');
  expect(formatValue(0)).toBe('0');
  expect(formatValue('France')).toBe('France');
  expect(formatValue(null)).toBe('');
  expect(formatValue(undefined)).toBe('');
  expect(formatValue(NaN)).toBe('NaN');
});

test('formats every value a template interpolates', () => {
  const formatter = formattedLabelTemplate('{a} {b}: {c} ({d}%)');

  expect(
    formatter?.({
      seriesName: 'Sales',
      name: 'Trains',
      value: 226243.46999999997,
      percent: 2.31,
    }),
  ).toBe('Sales Trains: 226k (2.31%)');
});

test('formats one dimension of a value, or all of them', () => {
  expect(
    formattedLabelTemplate('{c1}')?.({ value: ['Trains', 714437.13] }),
  ).toBe('714k');
  expect(
    formattedLabelTemplate('{c}')?.({ value: ['Trains', 714437.13] }),
  ).toBe('Trains, 714k');
});

test('leaves a template that interpolates no value to ECharts', () => {
  expect(formattedLabelTemplate('{b}')).toBeUndefined();
  expect(formattedLabelTemplate('Total')).toBeUndefined();
});

test('leaves a template using a placeholder it does not implement alone', () => {
  // Half-understanding `{@sales}` would silently drop it from the label.
  expect(formattedLabelTemplate('{b}: {c} of {@sales}')).toBeUndefined();
  expect(formattedLabelTemplate('{b}: {c}\n{hr|}')).toBeUndefined();
});

test('reads a missing field as empty rather than "undefined"', () => {
  expect(formattedLabelTemplate('{a}{b}{d}{c}')?.({ value: 5 })).toBe('5');
});

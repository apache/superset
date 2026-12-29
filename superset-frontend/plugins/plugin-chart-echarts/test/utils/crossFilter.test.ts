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
import { GenericDataType } from '@apache-superset/core/common';
import { getTimeFormatter } from '@superset-ui/core';
import { EMPTY_STRING, NULL_STRING } from '../../src/constants';
import {
  dimensionFilter,
  formatCrossFilterDimensionValue,
  getSelectedCrossFilterKeys,
  toJsonSafeFilterValue,
  toKeyPart,
} from '../../src/utils/crossFilter';

test('selected cross-filter keys are read from an array or an object', () => {
  expect(getSelectedCrossFilterKeys(['a', 'b'])).toEqual(['a', 'b']);
  expect(getSelectedCrossFilterKeys({ 0: 'a', 1: 'b' })).toEqual(['a', 'b']);
  expect(getSelectedCrossFilterKeys(null)).toEqual([]);
  expect(getSelectedCrossFilterKeys(undefined)).toEqual([]);
  expect(getSelectedCrossFilterKeys('a')).toEqual([]);
  expect(getSelectedCrossFilterKeys(1)).toEqual([]);
});

test('a bigint key part does not match the same decimal string', () => {
  expect(toKeyPart(42n)).toEqual({ bigint: '42' });
  expect(JSON.stringify([toKeyPart(42n)])).not.toBe(JSON.stringify(['42']));
  expect(JSON.stringify([toKeyPart(42n)])).not.toBe(JSON.stringify([42]));
  expect(toKeyPart(null)).toBeNull();
  expect(toKeyPart(undefined)).toBeNull();
  expect(toKeyPart(new Date('2024-01-02T03:04:05.000Z'))).toBe(
    '2024-01-02T03:04:05.000Z',
  );
});

test('a bigint filter value is a JSON-safe decimal string', () => {
  expect(toJsonSafeFilterValue(42n)).toBe('42');
  expect(toJsonSafeFilterValue('42')).toBe('42');
  expect(toJsonSafeFilterValue(42)).toBe(42);
});

test('a dimension filter is IS NULL or a single-value IN', () => {
  expect(dimensionFilter('name', null)).toEqual({ col: 'name', op: 'IS NULL' });
  expect(dimensionFilter('name', '')).toEqual({
    col: 'name',
    op: 'IN',
    val: [''],
  });
  expect(dimensionFilter('id', 42n)).toEqual({
    col: 'id',
    op: 'IN',
    val: ['42'],
  });
});

test('a dimension chip keeps null, an empty string, and a year distinct', () => {
  expect(formatCrossFilterDimensionValue('name', null)).toBe(NULL_STRING);
  expect(formatCrossFilterDimensionValue('name', '')).toBe(EMPTY_STRING);
  expect(formatCrossFilterDimensionValue('year', 2024)).toBe('2024');

  const epoch = Date.parse('2024-01-02T00:00:00.000Z');
  expect(
    formatCrossFilterDimensionValue('order_date', epoch, {
      coltypeMapping: { order_date: GenericDataType.Temporal },
      timeFormat: '%Y-%m-%d',
    }),
  ).toBe(getTimeFormatter('%Y-%m-%d')(new Date(epoch)));
});

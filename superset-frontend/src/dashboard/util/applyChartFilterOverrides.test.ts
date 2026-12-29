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
import { DataMaskStateWithId } from '@superset-ui/core';
import applyChartFilterOverrides from './applyChartFilterOverrides';

const dataMask = {
  clinic: {
    id: 'clinic',
    extraFormData: { filters: [{ col: 'clinic', op: 'IN', val: ['A'] }] },
    filterState: { value: ['A'] },
  },
} as DataMaskStateWithId;

test('returns the same data mask when the chart has no override', () => {
  expect(applyChartFilterOverrides(dataMask)).toBe(dataMask);
});

test('replaces the value without touching the dashboard data mask', () => {
  const result = applyChartFilterOverrides(dataMask, {
    clinic: { extraFormData: {}, filterState: { value: undefined } },
  });
  expect(result.clinic.extraFormData).toEqual({});
  expect(dataMask.clinic.filterState?.value).toEqual(['A']);
});

test('ignores a filter that is not on the dashboard', () => {
  const result = applyChartFilterOverrides(dataMask, {
    other: { extraFormData: {} },
  });
  expect(result).toEqual(dataMask);
});

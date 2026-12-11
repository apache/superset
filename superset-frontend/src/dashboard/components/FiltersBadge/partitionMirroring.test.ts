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
import type { DataMaskStateWithId } from '@superset-ui/core';
import type { PartitionFilterMapping } from '@superset-ui/chart-controls';
import { indicatorNarrowsPartition } from './partitionMirroring';

const MAPPING: PartitionFilterMapping = {
  partition_column: 'dt_epoch',
  mapped_column: 'end_of_call',
  active: true,
  is_monotonic: true,
  mirrorable_operators: ['<', '<=', '==', '>', '>=', 'IN', 'TEMPORAL_RANGE'],
};

const CHART_FORM_DATA = {
  datasource: '22__table',
  viz_type: 'table',
  adhoc_filters: [
    {
      expressionType: 'SIMPLE' as const,
      clause: 'WHERE' as const,
      subject: 'end_of_call',
      operator: 'TEMPORAL_RANGE' as const,
      comparator: '2026-01-01 : 2026-02-01',
    },
  ],
};

const DATA_MASK = {
  time: {
    id: 'time',
    extraFormData: { time_range: '2026-01-01 : 2026-01-15' },
    filterState: {},
  },
  country: {
    id: 'country',
    extraFormData: {
      filters: [{ col: 'country', op: 'IN' as const, val: ['US'] }],
    },
    filterState: {},
  },
  emptyTime: {
    id: 'emptyTime',
    extraFormData: { time_range: 'No filter' },
    filterState: {},
  },
} as unknown as DataMaskStateWithId;

test('a time range lands on the column the chart filters by time', () => {
  // The dashboard's time range replaces the chart's own, on `end_of_call`,
  // which is the mapped column.
  expect(
    indicatorNarrowsPartition(
      { name: 'Call time', path: ['time'] },
      DATA_MASK,
      CHART_FORM_DATA,
      MAPPING,
    ),
  ).toBe(true);
});

test('a filter on any other column narrows no partition', () => {
  expect(
    indicatorNarrowsPartition(
      { name: 'Country', column: 'country', path: ['country'] },
      DATA_MASK,
      CHART_FORM_DATA,
      MAPPING,
    ),
  ).toBe(false);
});

test('"No filter" narrows nothing', () => {
  expect(
    indicatorNarrowsPartition(
      { name: 'Call time', path: ['emptyTime'] },
      DATA_MASK,
      CHART_FORM_DATA,
      MAPPING,
    ),
  ).toBe(false);
});

test('a chart with no time filter is filtered on the default datetime column', () => {
  expect(
    indicatorNarrowsPartition(
      { name: 'Call time', path: ['time'] },
      DATA_MASK,
      { datasource: '22__table', viz_type: 'table' },
      MAPPING,
      'end_of_call',
    ),
  ).toBe(true);
  expect(
    indicatorNarrowsPartition(
      { name: 'Call time', path: ['time'] },
      DATA_MASK,
      { datasource: '22__table', viz_type: 'table' },
      MAPPING,
      'start_of_call',
    ),
  ).toBe(false);
});

test('without a mapping, or one that mirrors nothing, there is no ⚡', () => {
  expect(
    indicatorNarrowsPartition(
      { name: 'Call time', path: ['time'] },
      DATA_MASK,
      CHART_FORM_DATA,
      null,
    ),
  ).toBe(false);
  expect(
    indicatorNarrowsPartition(
      { name: 'Call time', path: ['time'] },
      DATA_MASK,
      CHART_FORM_DATA,
      { ...MAPPING, evaluable: false },
    ),
  ).toBe(false);
});

test('a cross-filter is read off the chart that emitted it', () => {
  const dataMask = {
    7: {
      id: 7,
      extraFormData: {
        filters: [{ col: 'end_of_call', op: '>=' as const, val: '2026-01-01' }],
      },
      filterState: {},
    },
  } as unknown as DataMaskStateWithId;

  expect(
    indicatorNarrowsPartition(
      { name: 'Chart 7', emitterId: 7 },
      dataMask,
      CHART_FORM_DATA,
      MAPPING,
    ),
  ).toBe(true);
});

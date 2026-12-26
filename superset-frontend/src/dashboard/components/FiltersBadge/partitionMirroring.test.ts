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
import { CHART_TYPE } from 'src/dashboard/util/componentTypes';
import { selectChartCrossFilters } from '../nativeFilters/selectors';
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

test('a cross-filter as the dashboard selector builds it is read off its emitter', () => {
  // The selector's path is a layout path, from ROOT_ID; the data mask is
  // keyed by the emitting chart, which only `emitterId` names.
  const dataMask = {
    7: {
      id: 7,
      extraFormData: {
        filters: [
          { col: 'end_of_call', op: 'IN' as const, val: ['2026-02-08'] },
        ],
      },
      filterState: { value: ['2026-02-08'], label: '2026-02-08' },
    },
  } as unknown as DataMaskStateWithId;
  const [indicator] = selectChartCrossFilters(
    dataMask,
    73,
    [
      {
        id: 'CHART-7',
        type: CHART_TYPE,
        children: [],
        parents: ['ROOT_ID', 'GRID_ID'],
        meta: { chartId: 7, sliceName: 'Calls', height: 10, width: 10 },
      },
    ],
    { 7: { id: 7, crossFilters: { scope: 'global', chartsInScope: [73] } } },
    new Set(['end_of_call']),
    new Set(),
  );

  expect(indicator.path?.[0]).toBe('ROOT_ID');
  expect(
    indicatorNarrowsPartition(indicator, dataMask, CHART_FORM_DATA, MAPPING),
  ).toBe(true);
});

test("a time range narrows the partition through any of the chart's time filters", () => {
  // The dashboard's range replaces every time-range filter's, so the mapped
  // column need not be the first.
  const twoTimes = {
    ...CHART_FORM_DATA,
    adhoc_filters: [
      { ...CHART_FORM_DATA.adhoc_filters[0], subject: 'start_of_call' },
      CHART_FORM_DATA.adhoc_filters[0],
    ],
  };

  expect(
    indicatorNarrowsPartition(
      { name: 'Call time', path: ['time'] },
      DATA_MASK,
      twoTimes,
      MAPPING,
    ),
  ).toBe(true);
});

test('a dashboard time column moves the range onto the column it names', () => {
  const dataMask = {
    time: {
      id: 'time',
      extraFormData: {
        time_range: '2026-01-01 : 2026-01-15',
        granularity_sqla: 'start_of_call',
      },
      filterState: {},
    },
  } as unknown as DataMaskStateWithId;

  expect(
    indicatorNarrowsPartition(
      { name: 'Call time', path: ['time'] },
      dataMask,
      CHART_FORM_DATA,
      MAPPING,
    ),
  ).toBe(false);
});

test('a grained equality from a time series narrows nothing', () => {
  const dataMask = {
    7: {
      id: 7,
      extraFormData: {
        filters: [
          {
            col: 'end_of_call',
            op: '==' as const,
            val: '2026-02-01',
            grain: 'P1D',
          },
        ],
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
  ).toBe(false);
});

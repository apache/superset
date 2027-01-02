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
  IndicatorStatus,
  selectNativeIndicatorsForChart,
} from 'src/dashboard/components/nativeFilters/selectors';
import type { RootState } from 'src/dashboard/types';
import getAppliedFilterSummary from './getAppliedFilterSummary';

jest.mock('src/dashboard/components/nativeFilters/selectors', () => ({
  ...jest.requireActual('src/dashboard/components/nativeFilters/selectors'),
  selectNativeIndicatorsForChart: jest.fn(),
}));
jest.mock('src/dashboard/util/charts/getIgnoredDashboardFilterIds', () => ({
  selectChartDatasources: () => undefined,
}));

const state = {
  charts: {
    1: {
      queriesResponse: [
        {
          from_dttm: Date.UTC(2026, 11, 1),
          to_dttm: Date.UTC(2026, 11, 30),
        },
      ],
    },
  },
  nativeFilters: { filters: { time: { filterType: 'filter_time' } } },
  dataMask: {},
  dashboardLayout: { present: {} },
  dashboardInfo: {},
} as unknown as RootState;

const mockIndicators = jest.mocked(selectNativeIndicatorsForChart);

test('lists applied filters, printing a time filter as inclusive dates', () => {
  mockIndicators.mockReturnValue([
    {
      name: 'Date of Service',
      value: 'Last month',
      path: ['time'],
      status: IndicatorStatus.Applied,
    },
    {
      name: 'Provider',
      value: 'A, B',
      path: ['provider'],
      status: IndicatorStatus.Applied,
    },
    { name: 'Payer', value: null, status: IndicatorStatus.Unset },
    {
      name: 'Visits by State',
      value: 'CA',
      path: ['8'],
      status: IndicatorStatus.CrossFilterApplied,
    },
  ]);

  expect(getAppliedFilterSummary(state, 1)).toEqual([
    ['Date of Service', '12/01/2026 - 12/29/2026'],
    ['Provider', 'A, B'],
    ['Visits by State', 'CA'],
    ['Downloaded', expect.any(String)],
  ]);
});

test('is empty when no filter is applied', () => {
  mockIndicators.mockReturnValue([]);
  expect(getAppliedFilterSummary(state, 1)).toEqual([]);
});

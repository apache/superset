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
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import { setChartFilterOverride } from 'src/dashboard/actions/dashboardState';
import ChartFilters from '.';

jest.mock('src/dashboard/actions/dashboardState', () => ({
  setChartFilterOverride: jest.fn(() => ({ type: 'override' })),
}));
jest.mock('src/components/Chart/chartAction', () => ({
  triggerQuery: jest.fn(() => ({ type: 'query' })),
}));
// stands in for the filter bar control: each button picks a value
jest.mock(
  '../nativeFilters/FilterBar/FilterControls/FilterValue',
  () =>
    ({ filter, onFilterSelectionChange }: any) =>
      ['A', 'B'].map(value => (
        <button
          type="button"
          key={value}
          onClick={() =>
            onFilterSelectionChange(filter, {
              extraFormData: {
                filters: [{ col: 'clinic', op: 'IN', val: [value] }],
              },
              filterState: { value: [value] },
            })
          }
        >
          pick {value}
        </button>
      )),
);

const global = {
  extraFormData: { filters: [{ col: 'clinic', op: 'IN', val: ['A'] }] },
  filterState: { value: ['A'] },
};

const state = (overrides = {}) => ({
  nativeFilters: {
    filters: {
      clinic: {
        id: 'clinic',
        name: 'Clinic',
        filterType: 'filter_select',
        chartsInScope: [1],
        controlValues: {},
      },
    },
  },
  dataMask: { clinic: { id: 'clinic', ...global } },
  dashboardState: { chartFilterOverrides: overrides },
  charts: { 1: {}, 2: {} },
});

const open = async (name = 'Chart filters', overrides = {}) => {
  render(<ChartFilters chartId={1} />, {
    useRedux: true,
    initialState: state(overrides),
  });
  await userEvent.click(screen.getByRole('button', { name }));
};

beforeEach(() => jest.clearAllMocks());

test('renders nothing for a chart outside every filter scope', () => {
  render(<ChartFilters chartId={2} />, {
    useRedux: true,
    initialState: state(),
  });
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
});

test('renders nothing on a dashboard with a single chart', () => {
  render(<ChartFilters chartId={1} />, {
    useRedux: true,
    initialState: { ...state(), charts: { 1: {} } },
  });
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
});

test('applies a different value to this chart only', async () => {
  await open();
  expect(await screen.findByText('Applied globally: A')).toBeInTheDocument();
  const apply = screen.getByRole('button', { name: 'Apply to this chart' });
  await userEvent.click(screen.getByRole('button', { name: 'pick A' }));
  expect(apply).toBeDisabled();
  await userEvent.click(screen.getByRole('button', { name: 'pick B' }));
  await userEvent.click(apply);
  expect(setChartFilterOverride).toHaveBeenCalledWith(
    1,
    'clinic',
    expect.objectContaining({ filterState: { value: ['B'] } }),
  );
});

test('resets a chart that differs from the dashboard', async () => {
  await open('Chart filters (differs from dashboard)', {
    1: { clinic: { filterState: { value: ['B'] } } },
  });
  await userEvent.click(
    await screen.findByRole('button', { name: 'Reset to dashboard value' }),
  );
  expect(setChartFilterOverride).toHaveBeenCalledWith(1, 'clinic');
});

test('offers nothing when the host hid the filter bar', () => {
  window.history.pushState({}, '', '?show_filters=0');
  render(<ChartFilters chartId={1} />, {
    useRedux: true,
    initialState: state(),
  });
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
  window.history.pushState({}, '', '/');
});

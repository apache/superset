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
import { act, render, screen } from 'spec/helpers/testing-library';
import { Provider } from 'react-redux';
import { Store } from 'redux';
import createMockStore from 'redux-mock-store';
import thunk from 'redux-thunk';
import { DataMaskStateWithId, NativeFilterType } from '@superset-ui/core';
import { FilterBarOrientation } from 'src/dashboard/types';
import type { FilterControlProps } from './types';
import FilterControls from './FilterControls';

// Each mocked control hands its `onOptionsEmptyChange` to the test, which
// plays the part of the options query.
const mockReporters: Record<string, (isEmpty: boolean) => void> = {};
jest.mock('./FilterControl', () => ({
  __esModule: true,
  default: ({ filter, onOptionsEmptyChange }: FilterControlProps) => {
    if (onOptionsEmptyChange) {
      mockReporters[filter.id] = isEmpty =>
        onOptionsEmptyChange(filter.id, isEmpty);
    }
    return <div>{filter.name}</div>;
  },
}));

const createFilter = (
  id: string,
  name: string,
  controlValues: Record<string, unknown> = {},
) => ({
  id,
  name,
  type: NativeFilterType.NativeFilter,
  filterType: 'filter_select',
  targets: [{ datasetId: 1, column: { name: 'country' } }],
  defaultDataMask: {},
  controlValues,
  cascadeParentIds: [],
  scope: { rootPath: ['ROOT_ID'], excluded: [] as string[] },
  chartsInScope: [1],
});

const filters = [
  createFilter('filter-1', 'Branch', { hideWhenEmpty: true }),
  createFilter('filter-2', 'Region'),
  createFilter('filter-3', 'Country', {
    hideWhenEmpty: true,
    enableEmptyFilter: true,
  }),
];

const getState = (
  orientation: FilterBarOrientation,
  appliedDataMask: DataMaskStateWithId = {},
) => ({
  dashboardInfo: {
    id: 1,
    filterBarOrientation: orientation,
    metadata: { native_filter_configuration: filters },
  },
  dashboardLayout: {
    present: {
      ROOT_ID: { type: 'ROOT', id: 'ROOT_ID', children: ['CHART-1'] },
      'CHART-1': {
        type: 'CHART',
        id: 'CHART-1',
        meta: { chartId: 1 },
        parents: ['ROOT_ID'],
      },
    },
  },
  charts: { 1: { id: 1, formData: {} } },
  dataMask: appliedDataMask,
  nativeFilters: {
    filters: Object.fromEntries(filters.map(filter => [filter.id, filter])),
    filterSets: {},
  },
  dashboardState: {
    directPathToChild: [],
    activeTabs: [],
    chartCustomizationItems: [],
  },
  sliceEntities: { slices: {} },
  datasources: {},
});

const filterControls = (
  orientation: FilterBarOrientation,
  appliedDataMask: DataMaskStateWithId = {},
  dataMaskSelected: DataMaskStateWithId = {},
) => (
  <Provider
    store={
      createMockStore([thunk])(getState(orientation, appliedDataMask)) as Store
    }
  >
    <FilterControls
      dataMaskSelected={dataMaskSelected}
      onFilterSelectionChange={jest.fn()}
      onPendingCustomizationDataMaskChange={jest.fn()}
      chartCustomizationValues={[]}
    />
  </Provider>
);

const renderFilterControls = (orientation: FilterBarOrientation) =>
  render(filterControls(orientation));

const maskOf = (value: string[] | null): DataMaskStateWithId => ({
  'filter-1': { id: 'filter-1', filterState: { value } },
});

test.each([FilterBarOrientation.Vertical, FilterBarOrientation.Horizontal])(
  'a filter whose options are empty leaves the %s filter bar and comes back when it has values',
  orientation => {
    renderFilterControls(orientation);
    expect(screen.getByText('Branch')).toBeInTheDocument();
    expect(screen.getByText('Region')).toBeInTheDocument();

    act(() => mockReporters['filter-1'](true));
    expect(screen.queryByText('Branch')).not.toBeInTheDocument();
    expect(screen.getByText('Region')).toBeInTheDocument();

    act(() => mockReporters['filter-1'](false));
    expect(screen.getByText('Branch')).toBeInTheDocument();
  },
);

test.each([FilterBarOrientation.Vertical, FilterBarOrientation.Horizontal])(
  'a filter cleared by a pending parent change stays in the %s filter bar until the change is applied',
  orientation => {
    const applied = maskOf(['Boston']);
    const cleared = maskOf(null);
    const { rerender } = render(filterControls(orientation, applied, applied));

    // The parent change is pending: the draft value is gone and there are no
    // options, but the applied value still filters the charts.
    rerender(filterControls(orientation, applied, cleared));
    act(() => mockReporters['filter-1'](true));
    expect(screen.getByText('Branch')).toBeInTheDocument();

    // Apply copies the cleared draft over the applied value.
    rerender(filterControls(orientation, cleared, cleared));
    expect(screen.queryByText('Branch')).not.toBeInTheDocument();
    expect(screen.getByText('Region')).toBeInTheDocument();
  },
);

test('empty options never hide a filter without the option', () => {
  renderFilterControls(FilterBarOrientation.Vertical);

  act(() => mockReporters['filter-2'](true));
  expect(screen.getByText('Region')).toBeInTheDocument();
});

test('empty options never hide a required filter, even with the option saved', () => {
  renderFilterControls(FilterBarOrientation.Vertical);

  act(() => mockReporters['filter-3'](true));
  expect(screen.getByText('Country')).toBeInTheDocument();
});

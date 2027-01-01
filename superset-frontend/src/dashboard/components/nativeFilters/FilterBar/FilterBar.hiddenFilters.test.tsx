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
import { Filter, NativeFilterType } from '@superset-ui/core';
import {
  act,
  createStore,
  fireEvent,
  render,
  screen,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import { stateWithoutNativeFilters } from 'spec/fixtures/mockStore';
import { FilterBarOrientation } from 'src/dashboard/types';
import FilterBar from '.';

jest.mock('./FilterControls/FilterValue', () => ({
  __esModule: true,
  default: () => <div data-test="filter-value" />,
}));

// The filter bar shows a loader until its initialization deadline passes.
const SLOW = { timeout: 3000 };

const baseFilter = {
  type: NativeFilterType.NativeFilter as const,
  filterType: 'filter_select',
  cascadeParentIds: [],
  controlValues: {},
  defaultDataMask: {},
  scope: { rootPath: ['ROOT_ID'], excluded: [] },
  targets: [{ datasetId: 1, column: { name: 'region' } }],
  description: '',
};

const filters: Record<string, Filter> = {
  'NATIVE_FILTER-visible': {
    ...baseFilter,
    id: 'NATIVE_FILTER-visible',
    name: 'Country',
  },
  'NATIVE_FILTER-hidden': {
    ...baseFilter,
    id: 'NATIVE_FILTER-hidden',
    name: 'Region',
    hidden: true,
  },
};

const renderBar = (
  orientation: FilterBarOrientation,
  { canEdit, flag }: { canEdit: boolean; flag: boolean },
) => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: flag };
  const store = createStore(
    {
      ...stateWithoutNativeFilters,
      dashboardInfo: {
        ...stateWithoutNativeFilters.dashboardInfo,
        id: 1,
        dash_edit_perm: canEdit,
        filterBarOrientation: orientation,
        metadata: {
          ...stateWithoutNativeFilters.dashboardInfo.metadata,
          native_filter_configuration: Object.values(filters),
        },
      },
      nativeFilters: { filters, filtersState: {} },
      dataMask: {},
    },
    reducerIndex,
  );
  return render(
    <FilterBar
      orientation={orientation}
      verticalConfig={{
        width: 280,
        height: 400,
        offset: 0,
        filtersOpen: true,
        toggleFiltersBar: jest.fn(),
      }}
    />,
    { store, useRedux: true, useRouter: true, useDnd: true },
  );
};

afterEach(() => {
  window.featureFlags = {};
});

test.each([FilterBarOrientation.Vertical, FilterBarOrientation.Horizontal])(
  'viewers do not see hidden filters (%s) but are told the owner applies one',
  async orientation => {
    renderBar(orientation, { canEdit: false, flag: true });
    expect(await screen.findByText('Country', {}, SLOW)).toBeInTheDocument();
    expect(screen.queryByText('Region')).not.toBeInTheDocument();
    expect(screen.getByTestId('hidden-filters-note')).toHaveTextContent(
      '1 filter applied by the owner',
    );
    expect(screen.queryByTestId('view-as-viewer-toggle')).toBeNull();
  },
);

test.each([FilterBarOrientation.Vertical, FilterBarOrientation.Horizontal])(
  'editors see hidden filters (%s) marked as hidden and no viewer note',
  async orientation => {
    renderBar(orientation, { canEdit: true, flag: true });
    expect(await screen.findByText('Region', {}, SLOW)).toBeInTheDocument();
    expect(screen.getByText('Country')).toBeInTheDocument();
    expect(screen.getByTestId('hidden-filter-indicator')).toBeInTheDocument();
    expect(screen.queryByTestId('hidden-filters-note')).toBeNull();
  },
);

test('editors can preview the viewer experience without saving', async () => {
  renderBar(FilterBarOrientation.Vertical, { canEdit: true, flag: true });
  expect(await screen.findByText('Region', {}, SLOW)).toBeInTheDocument();
  await act(async () => {
    fireEvent.click(screen.getByRole('switch', { name: 'View as viewer' }));
  });
  expect(screen.queryByText('Region')).not.toBeInTheDocument();
  expect(screen.getByTestId('hidden-filters-note')).toBeInTheDocument();
  await act(async () => {
    fireEvent.click(screen.getByRole('switch', { name: 'View as viewer' }));
  });
  expect(screen.getByText('Region')).toBeInTheDocument();
});

test.each([true, false])(
  'with the flag off a stored hidden setting is ignored (editor=%s)',
  async canEdit => {
    renderBar(FilterBarOrientation.Vertical, { canEdit, flag: false });
    expect(await screen.findByText('Region', {}, SLOW)).toBeInTheDocument();
    expect(screen.getByText('Country')).toBeInTheDocument();
    expect(screen.queryByTestId('hidden-filter-indicator')).toBeNull();
    expect(screen.queryByTestId('hidden-filters-note')).toBeNull();
    expect(screen.queryByTestId('view-as-viewer-toggle')).toBeNull();
  },
);

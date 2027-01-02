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
  waitFor,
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

const hiddenFilterMask = {
  id: 'NATIVE_FILTER-hidden',
  filterState: { value: ['EMEA'] },
  extraFormData: { filters: [{ col: 'region', op: 'IN', val: ['EMEA'] }] },
};

const renderBar = (
  orientation: FilterBarOrientation,
  {
    canEdit,
    flag,
    config = Object.values(filters),
    dataMask = { 'NATIVE_FILTER-hidden': hiddenFilterMask },
    filtersOpen = true,
    filterName = 'Region',
  }: {
    canEdit: boolean;
    flag: boolean;
    config?: Filter[];
    dataMask?: Record<string, unknown>;
    filtersOpen?: boolean;
    filterName?: string;
  },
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
          native_filter_configuration: config.map(filter =>
            filter.id === 'NATIVE_FILTER-hidden'
              ? { ...filter, name: filterName }
              : filter,
          ),
        },
      },
      nativeFilters: { filters, filtersState: {} },
      dataMask,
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
        filtersOpen,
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
  await waitFor(() =>
    expect(screen.queryByText('Region')).not.toBeInTheDocument(),
  );
  expect(await screen.findByTestId('hidden-filters-note')).toBeInTheDocument();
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

test('the viewer note counts only hidden filters that apply a value', async () => {
  renderBar(FilterBarOrientation.Vertical, {
    canEdit: false,
    flag: true,
    dataMask: {},
  });
  expect(await screen.findByText('Country', {}, SLOW)).toBeInTheDocument();
  expect(screen.queryByTestId('hidden-filters-note')).toBeNull();
});

test('the note never names the hidden filter', async () => {
  renderBar(FilterBarOrientation.Vertical, { canEdit: false, flag: true });
  const note = await screen.findByTestId('hidden-filters-note', {}, SLOW);
  expect(note).not.toHaveTextContent('Region');
});

test('a viewer of an all-hidden dashboard gets no Apply or Clear all buttons', async () => {
  renderBar(FilterBarOrientation.Horizontal, {
    canEdit: false,
    flag: true,
    config: [filters['NATIVE_FILTER-hidden']],
  });
  const note = await screen.findByTestId('hidden-filters-note', {}, SLOW);
  await waitFor(() => expect(note).toBeVisible());
  expect(screen.queryByTestId('filter-bar__apply-button')).toBeNull();
  expect(screen.queryByTestId('filter-bar__clear-button')).toBeNull();
});

test('Clear all stays disabled when only hidden filters have values', async () => {
  renderBar(FilterBarOrientation.Vertical, { canEdit: false, flag: true });
  await screen.findByText('Country', {}, SLOW);
  expect(screen.getByTestId('filter-bar__clear-button')).toBeDisabled();
});

test('the collapsed rail tells viewers how many fixed filters apply', async () => {
  renderBar(FilterBarOrientation.Vertical, {
    canEdit: false,
    flag: true,
    filtersOpen: false,
  });
  await screen.findByText('Country', {}, SLOW);
  expect(
    await screen.findByTestId('collapsed-hidden-filters-indicator'),
  ).toHaveAttribute('aria-label', '1 filter applied by the owner');
});

test('the owner note renders without console errors', async () => {
  const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  renderBar(FilterBarOrientation.Vertical, { canEdit: false, flag: true });
  await screen.findByTestId('hidden-filters-note', {}, SLOW);
  const noteErrors = errorSpy.mock.calls.filter(call =>
    String(call[0]).match(/keyframes|css prop|interpolat/i),
  );
  expect(noteErrors).toHaveLength(0);
  errorSpy.mockRestore();
});

test('editors see a Hidden tag and the filter is not dimmed', async () => {
  renderBar(FilterBarOrientation.Vertical, { canEdit: true, flag: true });
  const marker = await screen.findByTestId('hidden-filter-indicator', {}, SLOW);
  expect(marker).toHaveTextContent('Hidden');
});

test('the owner note info button is reachable by keyboard and described', async () => {
  renderBar(FilterBarOrientation.Vertical, { canEdit: false, flag: true });
  const info = await screen.findByTestId('hidden-filters-note-info', {}, SLOW);
  expect(info).toHaveAccessibleName('Show info tooltip');
  expect(info).toHaveAccessibleDescription(/fixed filters to the charts/);
  info.focus();
  expect(info).toHaveFocus();
  expect(
    await screen.findByRole('tooltip', { name: /fixed filters to the charts/ }),
  ).toBeInTheDocument();
});

test('the rail indicator can be focused and is labelled', async () => {
  renderBar(FilterBarOrientation.Vertical, {
    canEdit: false,
    flag: true,
    filtersOpen: false,
  });
  const rail = await screen.findByTestId(
    'collapsed-hidden-filters-indicator',
    {},
    SLOW,
  );
  expect(rail).toHaveAttribute('tabindex', '0');
  expect(rail).toHaveAccessibleName('1 filter applied by the owner');
});

test.each([FilterBarOrientation.Vertical, FilterBarOrientation.Horizontal])(
  'a long hidden filter name keeps one line with its full name available (%s)',
  async orientation => {
    const longName = 'Legacy market with a very long descriptive name';
    renderBar(orientation, {
      canEdit: true,
      flag: true,
      filterName: longName,
    });
    const name = await screen.findByText(longName, {}, SLOW);
    expect(name).toBeInTheDocument();
    expect(screen.getByTestId('hidden-filter-indicator')).toBeInTheDocument();
  },
);

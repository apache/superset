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
  render,
  screen,
  waitFor,
  act,
  userEvent,
} from 'spec/helpers/testing-library';
import { getSelectExtraFormData } from 'src/filters/utils';
import { Provider } from 'react-redux';
import { createStore } from 'redux';
import createMockStore from 'redux-mock-store';
import thunk from 'redux-thunk';
import {
  NativeFilterType,
  DatasourceType,
  SupersetClient,
  buildQueryObject,
} from '@superset-ui/core';
import type { DataMask, Filter } from '@superset-ui/core';
import { mergeExtraFormData, withNativeFilterProvenance } from '../../utils';
import { onFiltersRefresh } from 'src/dashboard/actions/dashboardState';
import dashboardStateReducer from 'src/dashboard/reducers/dashboardState';
import FilterValue from './FilterValue';
import { getNativeFilterLoadErrors } from 'src/dashboard/util/nativeFilterLoadErrors';
import getFormDataWithExtraFilters from 'src/dashboard/util/charts/getFormDataWithExtraFilters';

const mockRequestChartData = jest.fn();
const mockGetClientErrorObject = jest.fn();
const mockSuperChartProps = jest.fn();
let mockRenderSelectPlugin = false;
jest.mock('src/components/Chart/chartAction', () => ({
  requestChartDataResolved: (...args: unknown[]) =>
    mockRequestChartData(...args),
}));

jest.mock('@superset-ui/core', () => {
  const original = jest.requireActual('@superset-ui/core');
  return {
    ...original,
    getChartMetadataRegistry: () => ({
      get: () => ({ enableNoResults: false }),
    }),
    SuperChart: (props: Record<string, unknown>) => {
      mockSuperChartProps(props);
      if (mockRenderSelectPlugin) {
        const SelectPlugin = jest.requireActual<
          typeof import('src/filters/components/Select/SelectFilterPlugin')
        >('src/filters/components/Select/SelectFilterPlugin').default;
        const transform = jest.requireActual<
          typeof import('src/filters/components/Select/transformProps')
        >('src/filters/components/Select/transformProps').default;
        return (
          <SelectPlugin
            {...transform(new original.ChartProps(props))}
            showOverflow={Boolean(props.showOverflow)}
            isRefreshing={Boolean(props.isRefreshing)}
            appSection={original.AppSection.Dashboard}
          />
        );
      }
      return (
        <div
          data-test="mock-super-chart"
          data-chart-type={props.chartType}
          data-queries={JSON.stringify(props.queriesData)}
        >
          SuperChart
        </div>
      );
    },
    isFeatureEnabled: () => false,
    getClientErrorObject: (...args: unknown[]) =>
      mockGetClientErrorObject(...args),
  };
});

jest.mock('../useFilterOutlined', () => ({
  useFilterOutlined: () => ({
    outlinedFilterId: undefined,
    lastUpdated: 0,
  }),
}));

const mockUseFilterDependencies = jest.fn().mockReturnValue({});
const mockUseTransitiveParentIds = jest.fn().mockReturnValue([]);
jest.mock('./state', () => ({
  useFilterDependencies: (...args: unknown[]) =>
    mockUseFilterDependencies(...args),
  useTransitiveParentIds: (...args: unknown[]) =>
    mockUseTransitiveParentIds(...args),
}));

const mockStore = createMockStore([thunk]);

// `dataMask` rides along on the filter FilterValue is handed, the way the
// filter bar assembles it, so the overrides have to allow it.
type MockFilter = Filter & { dataMask?: DataMask };

const createMockFilter = (overrides: Partial<MockFilter> = {}): MockFilter => ({
  id: 'NATIVE_FILTER-1',
  name: 'Test Filter',
  filterType: 'filter_select',
  targets: [{ datasetId: 1, column: { name: 'country' } }],
  defaultDataMask: {},
  controlValues: {},
  cascadeParentIds: [],
  scope: { rootPath: ['ROOT_ID'], excluded: [] },
  type: NativeFilterType.NativeFilter,
  description: 'Test filter description',
  ...overrides,
});

const getDefaultStoreState = () => ({
  dashboardInfo: { id: 1 },
  dashboardState: {
    isRefreshing: false,
    isFiltersRefreshing: false,
    directPathToChild: [] as string[],
    directPathLastUpdated: 0,
  },
  nativeFilters: {
    filters: {
      'NATIVE_FILTER-1': createMockFilter(),
    },
    filterSets: {},
  },
  dataMask: {},
  charts: {},
  dashboardLayout: { present: {} },
});

const defaultProps = {
  filter: createMockFilter(),
  dataMaskSelected: {},
  onFilterSelectionChange: jest.fn(),
  inView: true,
};

function renderFilterValue(
  propOverrides: Record<string, unknown> = {},
  stateOverrides: Record<string, unknown> = {},
) {
  const state = { ...getDefaultStoreState(), ...stateOverrides };
  const store = mockStore(state);
  const mergedProps = { ...defaultProps, ...propOverrides };
  return render(
    <Provider store={store}>
      <FilterValue {...(mergedProps as typeof defaultProps)} />
    </Provider>,
  );
}

beforeEach(() => {
  mockRenderSelectPlugin = false;
  jest.clearAllMocks();
  // Exercise the real parsing so each rejection shape is handled as in
  // production.
  mockGetClientErrorObject.mockImplementation(
    jest.requireActual('@superset-ui/core').getClientErrorObject,
  );
});

test('semantic range renders without fetching bounds', async () => {
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({});
  mockRequestChartData.mockResolvedValue([{ data: [{ min: 1, max: 2 }] }]);
  renderFilterValue({
    filter: createMockFilter({
      filterType: 'filter_range',
      targets: [
        {
          datasetId: 3,
          datasourceType: DatasourceType.SemanticView,
          column: { name: 'Orders.age' },
        },
      ],
    }),
  });
  await waitFor(() =>
    expect(screen.getByTestId('mock-super-chart')).toBeInTheDocument(),
  );
  expect(mockRequestChartData).not.toHaveBeenCalled();
  expect(screen.queryByRole('status')).not.toBeInTheDocument();
});

test('renders loading spinner when filter has a data source', () => {
  mockRequestChartData.mockReturnValue(new Promise(() => {}));

  renderFilterValue();

  expect(screen.getByRole('status')).toBeInTheDocument();
  expect(screen.queryByTestId('mock-super-chart')).not.toBeInTheDocument();
});

test('renders SuperChart after data loads successfully', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);

  renderFilterValue();

  await waitFor(() => {
    expect(screen.getByTestId('mock-super-chart')).toBeInTheDocument();
  });

  expect(screen.queryByRole('status')).not.toBeInTheDocument();
});

test.each([true, false])(
  'refreshes native filter options with the dashboard refresh force (%s) without changing the selection',
  async force => {
    const initialData = [
      { data: [{ personne: 'paul' }, { personne: 'pierre' }] },
    ];
    const refreshedData = [
      {
        data: [...initialData[0].data, { personne: 'jacques' }],
      },
    ];
    mockRequestChartData
      .mockResolvedValueOnce(initialData)
      .mockResolvedValueOnce(refreshedData);
    const filter = {
      ...createMockFilter({
        targets: [{ datasetId: 1, column: { name: 'personne' } }],
      }),
      dataMask: { filterState: { value: ['paul'] } },
    };
    const initialState = getDefaultStoreState();
    const store = createStore(
      (
        state: typeof initialState = initialState,
        action: { type: string },
      ) => ({
        ...state,
        dashboardState: {
          ...state.dashboardState,
          ...dashboardStateReducer(state.dashboardState, action),
        },
      }),
    );
    const onFilterSelectionChange = jest.fn();
    render(
      <Provider store={store}>
        <FilterValue
          {...defaultProps}
          filter={filter}
          onFilterSelectionChange={onFilterSelectionChange}
        />
      </Provider>,
    );
    expect(await screen.findByTestId('mock-super-chart')).toHaveAttribute(
      'data-queries',
      JSON.stringify(initialData),
    );
    expect(mockRequestChartData).toHaveBeenLastCalledWith(
      expect.objectContaining({ force: false }),
    );

    act(() => {
      store.dispatch(onFiltersRefresh(force));
    });

    await waitFor(() => {
      expect(screen.getByTestId('mock-super-chart')).toHaveAttribute(
        'data-queries',
        JSON.stringify(refreshedData),
      );
    });
    expect(mockRequestChartData).toHaveBeenCalledTimes(2);
    expect(mockRequestChartData).toHaveBeenLastCalledWith(
      expect.objectContaining({ force }),
    );
    expect(onFilterSelectionChange).not.toHaveBeenCalled();
  },
);

test('forwards the dashboard async override to the request', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);

  renderFilterValue(
    {},
    { dashboardInfo: { id: 1, metadata: { async_mode: 'force_off' } } },
  );

  await waitFor(() => {
    expect(mockRequestChartData).toHaveBeenCalled();
  });
  // Filter requests carry the dashboard's override so they follow the same async
  // policy as the dashboard's charts.
  expect(mockRequestChartData).toHaveBeenLastCalledWith(
    expect.objectContaining({
      requestParams: expect.objectContaining({
        async_mode_override: 'force_off',
      }),
    }),
  );
});

test('a time_range parent cascade falls back to the cached main_dttm_col', async () => {
  const getSpy = jest.spyOn(SupersetClient, 'get');
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({ time_range: 'Last week' });
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);

  renderFilterValue(
    {},
    { datasources: { '1__table': { uid: '1__table', main_dttm_col: 'ds' } } },
  );

  await waitFor(() => {
    expect(mockRequestChartData).toHaveBeenCalled();
  });
  expect(mockRequestChartData).toHaveBeenLastCalledWith(
    expect.objectContaining({
      formData: expect.objectContaining({
        granularity_sqla: 'ds',
        extra_form_data: { time_range: 'Last week' },
      }),
    }),
  );
  // The datasource is already cached, so no metadata request is made.
  expect(getSpy).not.toHaveBeenCalled();
  getSpy.mockRestore();
  mockUseFilterDependencies.mockReturnValue({});
});

test('a time_range parent cascade fetches metadata for an uncached filter dataset', async () => {
  const getSpy = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { uid: '1__table', main_dttm_col: 'ds' },
  } as unknown as Awaited<ReturnType<typeof SupersetClient.get>>);
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({ time_range: 'Last week' });
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);

  renderFilterValue({}, { datasources: {} });

  await waitFor(() => {
    expect(getSpy).toHaveBeenCalledWith({
      endpoint: '/fetch_datasource_metadata?datasourceKey=1__table',
    });
  });
  getSpy.mockRestore();
  mockUseFilterDependencies.mockReturnValue({});
});

test('filters without a time_range parent do not fetch datasource metadata', async () => {
  const getSpy = jest.spyOn(SupersetClient, 'get');
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({});
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);

  renderFilterValue({}, { datasources: {} });

  await waitFor(() => {
    expect(mockRequestChartData).toHaveBeenCalled();
  });
  expect(getSpy).not.toHaveBeenCalled();
  expect(mockRequestChartData).toHaveBeenLastCalledWith(
    expect.objectContaining({
      formData: expect.not.objectContaining({ granularity_sqla: 'ds' }),
    }),
  );
  getSpy.mockRestore();
});

const FRIENDLY_MESSAGE = 'Sorry, something went wrong. Try again later.';
const NETWORK_MESSAGE = 'Network error while attempting to fetch resource';

// The compact ErrorAlert shows only its title inline; the message is in a
// hover tooltip and a click-to-open modal. Open both so every rendered
// surface is checked.
async function expectErrorAlert(title: string, message: string) {
  const trigger = await screen.findByText(title);
  await userEvent.hover(trigger);
  expect(await screen.findByRole('tooltip')).toHaveTextContent(
    `${title}: ${message}`,
  );
  await userEvent.click(trigger);
  expect(await screen.findByRole('dialog')).toHaveTextContent(message);
}

function expectNotInDocument(...fragments: string[]) {
  fragments.forEach(fragment => {
    expect(document.body.textContent).not.toContain(fragment);
  });
}

test('renders error state when API call fails', async () => {
  mockRequestChartData.mockRejectedValue(
    new Response(JSON.stringify({ message: 'Server Error' }), { status: 500 }),
  );

  renderFilterValue();

  await expectErrorAlert('Cannot load filter', FRIENDLY_MESSAGE);
  expectNotInDocument('Server Error', 'Network error');
});

test('records a failed filter query for the embedded load tracker until a retry succeeds', async () => {
  mockRequestChartData
    .mockRejectedValueOnce({ status: 502, statusText: 'Bad Gateway' })
    .mockResolvedValueOnce([{ data: [{ country: 'US' }] }]);
  renderFilterValue();

  const retry = await screen.findByRole('button', { name: 'Retry filter' });
  expect(getNativeFilterLoadErrors().has('NATIVE_FILTER-1')).toBe(true);

  await userEvent.click(retry);
  await screen.findByTestId('mock-super-chart');
  expect(getNativeFilterLoadErrors().has('NATIVE_FILTER-1')).toBe(false);
});

test('clears the recorded filter query failure on unmount', async () => {
  mockRequestChartData.mockRejectedValueOnce({
    status: 502,
    statusText: 'Bad Gateway',
  });
  const { unmount } = renderFilterValue();

  await screen.findByRole('button', { name: 'Retry filter' });
  expect(getNativeFilterLoadErrors().has('NATIVE_FILTER-1')).toBe(true);

  unmount();
  expect(getNativeFilterLoadErrors().has('NATIVE_FILTER-1')).toBe(false);
});

test('does not expose database error details without an error_type', async () => {
  const dbError =
    'Error: Received ClickHouse exception, code: 396, DB::Exception: Limit for temporary files size exceeded. (TOO_MANY_ROWS_OR_BYTES) (for url https://db.internal:8443)';
  mockRequestChartData.mockRejectedValue(
    new Response(JSON.stringify({ errors: [{ message: dbError }] }), {
      status: 500,
    }),
  );

  renderFilterValue();

  await expectErrorAlert('Cannot load filter', FRIENDLY_MESSAGE);
  expectNotInDocument(
    'ClickHouse',
    'DB::Exception',
    'TOO_MANY_ROWS_OR_BYTES',
    '396',
    'db.internal',
    'Network error',
  );
});

test('does not expose the message of a server-side failure without a response body', async () => {
  // e.g. the async query path rejecting after a query task failed
  mockRequestChartData.mockRejectedValue(new Error('some server message'));

  renderFilterValue();

  await expectErrorAlert('Cannot load filter', FRIENDLY_MESSAGE);
  expectNotInDocument('some server message', 'Network error');
});

test.each([
  ['Chromium', 'Failed to fetch'],
  ['Firefox', 'NetworkError when attempting to fetch resource.'],
  ['Safari', 'Load failed'],
])(
  'shows the network error when the request gets no response (%s)',
  async (_browser, fetchMessage) => {
    mockRequestChartData.mockRejectedValue(new TypeError(fetchMessage));

    renderFilterValue();

    await expectErrorAlert('Network error', NETWORK_MESSAGE);
    expectNotInDocument('Cannot load filter', FRIENDLY_MESSAGE);
  },
);

test('does not fetch data when filter has not been in view', () => {
  renderFilterValue({ inView: false });

  expect(mockRequestChartData).not.toHaveBeenCalled();
});

test('fetches data when inView is false if filter has requiredFirst', () => {
  mockRequestChartData.mockReturnValue(new Promise(() => {}));
  const requiredFirstFilter = createMockFilter({
    requiredFirst: true,
  });
  renderFilterValue({ filter: requiredFirstFilter, inView: false });

  expect(mockRequestChartData).toHaveBeenCalled();
});

test('does not fetch data when inView is false if filter is filter_time even with requiredFirst', () => {
  const requiredFirstTimeFilter = createMockFilter({
    requiredFirst: true,
    filterType: 'filter_time',
  });
  renderFilterValue({ filter: requiredFirstTimeFilter, inView: false });

  expect(mockRequestChartData).not.toHaveBeenCalled();
});

const hideWhenEmptyFilter = createMockFilter({
  controlValues: { hideWhenEmpty: true },
});

test('a filter that hides when empty reports empty options', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  const onOptionsEmptyChange = jest.fn();

  renderFilterValue({ filter: hideWhenEmptyFilter, onOptionsEmptyChange });

  await waitFor(() => {
    expect(onOptionsEmptyChange).toHaveBeenCalledWith('NATIVE_FILTER-1', true);
  });
  expect(onOptionsEmptyChange).not.toHaveBeenCalledWith(
    'NATIVE_FILTER-1',
    false,
  );
});

test('a filter that hides when empty reports options that have values', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);
  const onOptionsEmptyChange = jest.fn();

  renderFilterValue({ filter: hideWhenEmptyFilter, onOptionsEmptyChange });

  await waitFor(() => {
    expect(onOptionsEmptyChange).toHaveBeenCalledWith('NATIVE_FILTER-1', false);
  });
  expect(onOptionsEmptyChange).not.toHaveBeenCalledWith(
    'NATIVE_FILTER-1',
    true,
  );
});

test('a filter that hides when empty ignores a search that matches nothing', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  const onOptionsEmptyChange = jest.fn();

  renderFilterValue({
    filter: {
      ...hideWhenEmptyFilter,
      dataMask: { ownState: { search: 'no match' } },
    },
    onOptionsEmptyChange,
  });

  await screen.findByTestId('mock-super-chart');
  expect(onOptionsEmptyChange).not.toHaveBeenCalled();
});

test('a filter that hides when empty reports nothing while its options load', () => {
  mockRequestChartData.mockReturnValue(new Promise(() => {}));
  const onOptionsEmptyChange = jest.fn();

  renderFilterValue({ filter: hideWhenEmptyFilter, onOptionsEmptyChange });

  expect(mockRequestChartData).toHaveBeenCalled();
  expect(onOptionsEmptyChange).not.toHaveBeenCalled();
});

test('a filter that hides when empty stays visible when its options fail to load', async () => {
  mockRequestChartData.mockRejectedValue(
    new Response(JSON.stringify({ message: 'Server Error' }), { status: 500 }),
  );
  const onOptionsEmptyChange = jest.fn();

  renderFilterValue({ filter: hideWhenEmptyFilter, onOptionsEmptyChange });

  await screen.findByText('Cannot load filter');
  expect(onOptionsEmptyChange).toHaveBeenCalledWith('NATIVE_FILTER-1', false);
  expect(onOptionsEmptyChange).not.toHaveBeenCalledWith(
    'NATIVE_FILTER-1',
    true,
  );
});

test('a filter that hides when empty loads its options while out of view', () => {
  mockRequestChartData.mockReturnValue(new Promise(() => {}));

  renderFilterValue({ filter: hideWhenEmptyFilter, inView: false });

  expect(mockRequestChartData).toHaveBeenCalled();
});

test('a filter that hides when empty drops its result when it unmounts', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  const onOptionsEmptyChange = jest.fn();

  const { unmount } = renderFilterValue({
    filter: hideWhenEmptyFilter,
    onOptionsEmptyChange,
  });
  await waitFor(() => {
    expect(onOptionsEmptyChange).toHaveBeenCalledWith('NATIVE_FILTER-1', true);
  });

  unmount();
  expect(onOptionsEmptyChange).toHaveBeenLastCalledWith(
    'NATIVE_FILTER-1',
    false,
  );
});

test('a filter without the option does not report its options', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  const onOptionsEmptyChange = jest.fn();

  renderFilterValue({ onOptionsEmptyChange });

  await screen.findByTestId('mock-super-chart');
  expect(onOptionsEmptyChange).not.toHaveBeenCalled();
});

// A filter with a value that is not applied yet (empty extraFormData).
const withPendingValue = (value: unknown, filterType = 'filter_select') => ({
  ...createMockFilter({ filterType }),
  dataMask: {
    id: 'NATIVE_FILTER-1',
    filterState: { value },
    extraFormData: {},
  },
});

test('fetches data when inView is false if the filter has a value to apply', () => {
  mockRequestChartData.mockReturnValue(new Promise(() => {}));
  renderFilterValue({ filter: withPendingValue(['CA']), inView: false });

  expect(mockRequestChartData).toHaveBeenCalled();
});

test('does not fetch data when inView is false if a range filter was cleared', () => {
  // [null, null] (e.g. from a cascade clear) has nothing to apply.
  renderFilterValue({
    filter: withPendingValue([null, null], 'filter_range'),
    inView: false,
  });

  expect(mockRequestChartData).not.toHaveBeenCalled();
});

test('does not render loading spinner when filter has no data source', () => {
  const filterWithoutDataSource = createMockFilter({
    targets: [{ column: { name: 'country' } }],
  });
  mockRequestChartData.mockReturnValue(new Promise(() => {}));

  renderFilterValue({ filter: filterWithoutDataSource });

  expect(screen.queryByRole('status')).not.toBeInTheDocument();
  expect(screen.getByTestId('mock-super-chart')).toBeInTheDocument();
});

const defaultFirstItemParentFilter = createMockFilter({
  id: 'NATIVE_FILTER-PARENT',
  controlValues: { defaultToFirstItem: true },
});
const guardChildFilter = createMockFilter({
  id: 'NATIVE_FILTER-CHILD',
  cascadeParentIds: ['NATIVE_FILTER-PARENT'],
});
const stateWithDefaultFirstItemParent = {
  nativeFilters: {
    filters: {
      'NATIVE_FILTER-CHILD': guardChildFilter,
      'NATIVE_FILTER-PARENT': defaultFirstItemParentFilter,
    },
    filterSets: {},
  },
};

test('guard: does not fetch while a defaultToFirstItem parent has not yet auto-selected', () => {
  // B should not fetch from unfiltered data before A selects.
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({});

  renderFilterValue(
    {
      filter: guardChildFilter,
      // Parent entry exists but filterState.value is undefined (no selection yet).
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': { filterState: {}, extraFormData: {} },
      },
    },
    stateWithDefaultFirstItemParent,
  );

  expect(mockRequestChartData).not.toHaveBeenCalled();
});

test('guard: fetches once a defaultToFirstItem parent has set its first value', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [{ model: 'Corolla' }] }]);
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({
    filters: [{ col: 'make', op: 'IN', val: ['Toyota'] }],
  });

  renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': {
          // Parent has auto-selected its first value → guard should pass.
          filterState: { value: ['Toyota'] },
          extraFormData: {
            filters: [{ col: 'make', op: 'IN', val: ['Toyota'] }],
          },
        },
      },
    },
    stateWithDefaultFirstItemParent,
  );

  await waitFor(() => {
    expect(mockRequestChartData).toHaveBeenCalled();
  });
});

test('guard: does not block fetch for a parent without defaultToFirstItem', async () => {
  // Non-defaultToFirstItem parents with values should pass the guard as before.
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({
    filters: [{ col: 'make', op: 'IN', val: ['Toyota'] }],
  });

  const regularParent = createMockFilter({ id: 'NATIVE_FILTER-PARENT' });

  renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': {
          filterState: { value: ['Toyota'] },
          extraFormData: {
            filters: [{ col: 'make', op: 'IN', val: ['Toyota'] }],
          },
        },
      },
    },
    {
      nativeFilters: {
        filters: {
          'NATIVE_FILTER-CHILD': guardChildFilter,
          'NATIVE_FILTER-PARENT': regularParent,
        },
        filterSets: {},
      },
    },
  );

  await waitFor(() => {
    expect(mockRequestChartData).toHaveBeenCalled();
  });
});

const regularParentState = {
  nativeFilters: {
    filters: {
      'NATIVE_FILTER-CHILD': guardChildFilter,
      'NATIVE_FILTER-PARENT': createMockFilter({ id: 'NATIVE_FILTER-PARENT' }),
    },
    filterSets: {},
  },
};

test('guard: does not fetch while a parent has a selection but no clauses yet', () => {
  // A plugin emits its reducer's initial mask (saved value, empty
  // extraFormData) on mount before computing the clauses. Fetching in that
  // window would scope the child's options by nothing.
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({});

  renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': {
          filterState: { value: ['Toyota'] },
          extraFormData: {},
        },
      },
    },
    regularParentState,
  );

  expect(mockRequestChartData).not.toHaveBeenCalled();
});

test('guard: fetches once the parent emits the clauses for its selection', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({});

  const { rerender } = renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': {
          filterState: { value: ['Toyota'] },
          extraFormData: {},
        },
      },
    },
    regularParentState,
  );
  expect(mockRequestChartData).not.toHaveBeenCalled();

  mockUseFilterDependencies.mockReturnValue({
    filters: [{ col: 'make', op: 'IN', val: ['Toyota'] }],
  });
  const store = mockStore({ ...getDefaultStoreState(), ...regularParentState });
  rerender(
    <Provider store={store}>
      <FilterValue
        {...defaultProps}
        filter={guardChildFilter}
        dataMaskSelected={{
          'NATIVE_FILTER-PARENT': {
            id: 'NATIVE_FILTER-PARENT',
            filterState: { value: ['Toyota'] },
            extraFormData: {
              filters: [{ col: 'make', op: 'IN', val: ['Toyota'] }],
            },
          },
        }}
      />
    </Provider>,
  );

  await waitFor(() => {
    expect(mockRequestChartData).toHaveBeenCalledTimes(1);
  });
  expect(
    mockRequestChartData.mock.calls[0][0].formData.extra_form_data,
  ).toEqual({
    filters: [{ col: 'make', op: 'IN', val: ['Toyota'] }],
  });
});

test('guard: a cleared parent does not block the fetch', async () => {
  // null and [] are cleared states, not pending selections.
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({});

  renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': {
          filterState: { value: [] },
          extraFormData: {},
        },
      },
    },
    regularParentState,
  );

  await waitFor(() => {
    expect(mockRequestChartData).toHaveBeenCalled();
  });
});

test('guard: provenance alone does not count as the parent clauses', () => {
  // Semantic-view masks carry semantic_selection_sources even before (and
  // without) any member clause.
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({});

  renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': {
          filterState: { value: ['Toyota'] },
          extraFormData: {
            semantic_selection_sources: [
              { datasource: '1__semantic_view', version: 1 },
            ],
          },
        },
      },
    },
    regularParentState,
  );

  expect(mockRequestChartData).not.toHaveBeenCalled();
});

test('guard: a selected NULL in a select parent is a pending selection', () => {
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({});

  renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': {
          filterState: { value: [null] },
          extraFormData: {},
        },
      },
    },
    regularParentState,
  );

  expect(mockRequestChartData).not.toHaveBeenCalled();
});

test('guard: a cleared range parent does not block the fetch', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({});

  renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': {
          filterState: { value: [null, null] },
          extraFormData: {},
        },
      },
    },
    {
      nativeFilters: {
        filters: {
          'NATIVE_FILTER-CHILD': guardChildFilter,
          'NATIVE_FILTER-PARENT': createMockFilter({
            id: 'NATIVE_FILTER-PARENT',
            filterType: 'filter_range',
          }),
        },
        filterSets: {},
      },
    },
  );

  await waitFor(() => {
    expect(mockRequestChartData).toHaveBeenCalled();
  });
});

test('guard: falls back to fetching when the parent never publishes clauses', async () => {
  // A parent whose plugin never mounts (stale saved state, failed options
  // query) must not leave the child waiting forever.
  jest.useFakeTimers();
  try {
    mockRequestChartData.mockResolvedValue([{ data: [] }]);
    mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
    mockUseFilterDependencies.mockReturnValue({});

    renderFilterValue(
      {
        filter: guardChildFilter,
        dataMaskSelected: {
          'NATIVE_FILTER-PARENT': {
            filterState: { value: ['Toyota'] },
            extraFormData: {},
          },
        },
      },
      regularParentState,
    );
    expect(mockRequestChartData).not.toHaveBeenCalled();

    act(() => {
      jest.advanceTimersByTime(1000);
    });

    expect(mockRequestChartData).toHaveBeenCalledTimes(1);
  } finally {
    jest.useRealTimers();
  }
});

test('loads an off-screen filter whose saved value has no clauses yet', () => {
  // The plugin must mount to publish the clauses dependent filters wait for.
  renderFilterValue({
    inView: false,
    filter: {
      ...createMockFilter(),
      dataMask: {
        id: 'NATIVE_FILTER-1',
        filterState: { value: ['Toyota'] },
        extraFormData: {},
      },
    },
  });

  expect(mockRequestChartData).toHaveBeenCalled();
});

test('does not load an off-screen filter whose saved value has clauses', () => {
  renderFilterValue({
    inView: false,
    filter: {
      ...createMockFilter(),
      dataMask: {
        id: 'NATIVE_FILTER-1',
        filterState: { value: ['Toyota'] },
        extraFormData: {
          filters: [{ col: 'make', op: 'IN', val: ['Toyota'] }],
        },
      },
    },
  });

  expect(mockRequestChartData).not.toHaveBeenCalled();
});

const autoSelectParentFilter = createMockFilter({
  id: 'NATIVE_FILTER-PARENT',
  filterType: 'filter_select',
  controlValues: { autoSelectSingleValue: true },
});
const stateWithAutoSelectParent = {
  nativeFilters: {
    filters: {
      'NATIVE_FILTER-CHILD': guardChildFilter,
      'NATIVE_FILTER-PARENT': autoSelectParentFilter,
    },
    filterSets: {},
  },
};

test('guard: does not fetch while an auto-select parent is settling after its own parent changed', () => {
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({});

  renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': {
          filterState: { value: undefined, autoSelectPending: true },
          extraFormData: {},
        },
      },
    },
    stateWithAutoSelectParent,
  );

  expect(mockRequestChartData).not.toHaveBeenCalled();
});

test('guard: does not wait on an auto-select parent that has nothing pending', async () => {
  // On load an auto-select parent with several options keeps no value; its
  // dependents must still load.
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({});

  renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': {
          filterState: { value: null, autoSelectEvaluated: true },
          extraFormData: {},
        },
      },
    },
    stateWithAutoSelectParent,
  );

  await waitFor(() => {
    expect(mockRequestChartData).toHaveBeenCalled();
  });
});

test('skips data fetch when cascade parent filters have no values selected', () => {
  // useFilterDependencies returns dependencies with a filter (from parent defaults),
  // but dataMaskSelected has no extraFormData for the parent -- counts disagree, so
  // the component skips the fetch.
  mockUseFilterDependencies.mockReturnValue({
    filters: [{ col: 'region', op: 'IN', val: ['US'] }],
  });
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);

  const childFilter = createMockFilter({
    id: 'NATIVE_FILTER-CHILD',
    cascadeParentIds: ['NATIVE_FILTER-PARENT'],
  });

  const stateWithParent = {
    nativeFilters: {
      filters: {
        'NATIVE_FILTER-CHILD': childFilter,
        'NATIVE_FILTER-PARENT': createMockFilter({
          id: 'NATIVE_FILTER-PARENT',
        }),
      },
      filterSets: {},
    },
  };

  renderFilterValue(
    {
      filter: childFilter,
      dataMaskSelected: {},
    },
    stateWithParent,
  );

  expect(mockRequestChartData).not.toHaveBeenCalled();
});

test('legacy permalink values require an explicit reset before the plugin can emit current identity', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  const onFilterSelectionChange = jest.fn();
  const filter = {
    ...createMockFilter({
      targets: [
        {
          datasetId: 7,
          datasourceType: DatasourceType.SemanticView,
          column: { name: 'Orders.status' },
          semantic_selection_version: 'cube-member-id-v1',
        },
      ],
    }),
    dataMask: { filterState: { value: ['Orders.status'] }, extraFormData: {} },
  };
  renderFilterValue({ filter, onFilterSelectionChange });
  expect(screen.getByText('Reselect saved filter values')).toBeInTheDocument();
  const warning = screen.getByRole('alert');
  const section = warning.querySelector('.ant-alert-section') as HTMLElement;
  const actions = warning.querySelector('.ant-alert-actions') as HTMLElement;
  // JSDOM does not lay out flex items; pin the wrapping and sizing mechanism.
  expect(warning.style.flexWrap).toBe('wrap');
  expect(section.style.flex).toBe('1 1 0%');
  expect(actions.style.marginInlineStart).toBe('0');
  expect(actions.style.maxWidth).toBe('100%');
  expect(actions.style.flexBasis).toBe('100%');
  expect(actions.style.order).toBe('1');
  const resetButton = screen.getByRole('button', {
    name: 'Reset and reselect values',
  });
  expect(actions).toContainElement(resetButton);
  expect(resetButton).toHaveStyleRule('white-space', 'normal');
  expect(resetButton).toHaveStyleRule('min-height', '32px');
  expect(resetButton).toHaveStyleRule('padding-block', '4px');
  expect(screen.queryByTestId('mock-super-chart')).not.toBeInTheDocument();
  await userEvent.click(
    screen.getByRole('button', { name: 'Reset and reselect values' }),
  );
  expect(onFilterSelectionChange).toHaveBeenCalledWith(filter, {
    filterState: {},
    ownState: {},
    extraFormData: {
      semantic_selection_sources: [
        { datasource: '7__semantic_view', version: 'cube-member-id-v1' },
      ],
    },
  });
});

test('semantic select still requests chart data for its options', async () => {
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({});
  mockRequestChartData.mockResolvedValue([
    { data: [{ 'Orders.status': 'Open' }] },
  ]);
  renderFilterValue({
    filter: createMockFilter({
      filterType: 'filter_select',
      targets: [
        {
          datasetId: 3,
          datasourceType: DatasourceType.SemanticView,
          column: { name: 'Orders.status' },
        },
      ],
    }),
  });
  await waitFor(() => expect(mockRequestChartData).toHaveBeenCalled());
  expect(mockRequestChartData.mock.calls[0][0].formData).toEqual(
    expect.objectContaining({
      datasource: '3__semantic_view',
      viz_type: 'filter_select',
    }),
  );
  await waitFor(() =>
    expect(screen.getByTestId('mock-super-chart')).toBeInTheDocument(),
  );
});

const semanticGrainControl = (semantic_selection_version?: string) =>
  createMockFilter({
    id: 'CHART_CUSTOMIZATION-grain',
    filterType: 'chart_customization_timegrain',
    targets: [
      {
        datasetId: 3,
        datasourceType: DatasourceType.SemanticView,
        semantic_selection_version,
      },
    ],
  });

async function emitFromPlugin(
  filter: Filter,
  dataMask: DataMask,
): Promise<jest.Mock> {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  const onFilterSelectionChange: jest.Mock = jest.fn();
  renderFilterValue({ filter, onFilterSelectionChange });
  await waitFor(() =>
    expect(screen.getByTestId('mock-super-chart')).toBeInTheDocument(),
  );
  expect(mockSuperChartProps).toHaveBeenCalled();
  const [props] = mockSuperChartProps.mock.lastCall as [
    { hooks: { setDataMask: (mask: DataMask) => void } },
  ];
  props.hooks.setDataMask(dataMask);
  return onFilterSelectionChange;
}

test.each([undefined, 'cube-member-id-v1'])(
  'a grain-only value carries no selection provenance (target version %s)',
  async version => {
    const filter: Filter = semanticGrainControl(version);
    const mask: DataMask = {
      filterState: { value: ['P1Y'] },
      extraFormData: { time_grain_sqla: 'P1Y' },
    };
    const onFilterSelectionChange: jest.Mock = await emitFromPlugin(
      filter,
      mask,
    );
    expect(onFilterSelectionChange).toHaveBeenCalledWith(filter, mask);
  },
);

test('a semantic member selection is still stamped with its provenance', async () => {
  const filter: Filter = createMockFilter({
    filterType: 'filter_select',
    targets: [
      {
        datasetId: 3,
        datasourceType: DatasourceType.SemanticView,
        column: { name: 'Orders.status' },
      },
    ],
  });
  const filters = [{ col: 'Orders.status', op: 'IN' as const, val: ['Open'] }];
  const onFilterSelectionChange: jest.Mock = await emitFromPlugin(filter, {
    filterState: { value: ['Open'] },
    extraFormData: { filters },
  });
  expect(onFilterSelectionChange).toHaveBeenCalledWith(filter, {
    filterState: { value: ['Open'] },
    extraFormData: {
      filters,
      semantic_selection_sources: [
        { datasource: '3__semantic_view', version: null },
      ],
    },
  });
});

test('a saved grain-only value is not reported as a stale selection', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  renderFilterValue({
    filter: {
      ...semanticGrainControl('cube-member-id-v1'),
      // Persisted before grain-only values stopped carrying provenance.
      dataMask: {
        filterState: { value: ['P1Y'] },
        extraFormData: {
          time_grain_sqla: 'P1Y',
          semantic_selection_sources: [
            { datasource: '3__semantic_view', version: null },
          ],
        },
      },
    },
  });
  await waitFor(() =>
    expect(screen.getByTestId('mock-super-chart')).toBeInTheDocument(),
  );
  expect(
    screen.queryByText('Reselect saved filter values'),
  ).not.toBeInTheDocument();
});

const grainControlOfType = (
  filterType: string,
  semantic_selection_version?: string,
): Filter =>
  createMockFilter({
    id:
      filterType === 'filter_timegrain'
        ? 'NATIVE_FILTER-grain'
        : 'CHART_CUSTOMIZATION-grain',
    filterType,
    targets: [
      {
        datasetId: 3,
        datasourceType: DatasourceType.SemanticView,
        semantic_selection_version,
      },
    ],
  });

const versionAfterApplying = (emitted: DataMask): string | undefined =>
  buildQueryObject({
    datasource: '3__semantic_view',
    viz_type: 'table',
    semantic_selection_version: 'cube-member-id-v1',
    extra_form_data: mergeExtraFormData({}, emitted.extraFormData),
  }).extras?.semantic_selection_version;

test.each(['chart_customization_timegrain', 'filter_timegrain'])(
  'clearing a %s control restores the chart identity',
  async filterType => {
    const onFilterSelectionChange: jest.Mock = await emitFromPlugin(
      grainControlOfType(filterType),
      { extraFormData: {}, filterState: { value: null, label: undefined } },
    );
    const emitted: DataMask = onFilterSelectionChange.mock.lastCall![1];
    expect(emitted.extraFormData?.semantic_selection_sources).toBeUndefined();
    expect(versionAfterApplying(emitted)).toBe('cube-member-id-v1');
  },
);

test.each(['chart_customization_timegrain', 'filter_timegrain'])(
  'a %s control saved without a default is not a stale selection',
  async filterType => {
    mockRequestChartData.mockResolvedValue([{ data: [] }]);
    renderFilterValue({
      filter: {
        ...grainControlOfType(filterType, 'cube-member-id-v1'),
        dataMask: { filterState: { value: null }, extraFormData: {} },
      },
    });
    await waitFor(() =>
      expect(screen.getByTestId('mock-super-chart')).toBeInTheDocument(),
    );
    expect(
      screen.queryByText('Reselect saved filter values'),
    ).not.toBeInTheDocument();
  },
);

test('clearing a semantic member filter still carries its provenance', async () => {
  const filter: Filter = createMockFilter({
    filterType: 'filter_select',
    targets: [
      {
        datasetId: 3,
        datasourceType: DatasourceType.SemanticView,
        column: { name: 'Orders.status' },
      },
    ],
  });
  const onFilterSelectionChange: jest.Mock = await emitFromPlugin(filter, {
    extraFormData: {},
    filterState: { value: null },
  });
  const emitted: DataMask = onFilterSelectionChange.mock.lastCall![1];
  expect(emitted.extraFormData?.semantic_selection_sources).toEqual([
    { datasource: '3__semantic_view', version: null },
  ]);
});

test.each([false, true])(
  'ordinary native values remain excluded after plugin emission (select first: %s)',
  async defaultToFirstItem => {
    const filter = createMockFilter({ controlValues: { defaultToFirstItem } });
    const mask: DataMask = {
      filterState: { value: ['US'] },
      extraFormData: { filters: [{ col: 'country', op: 'IN', val: ['US'] }] },
    };
    let change: jest.Mock;
    if (defaultToFirstItem) {
      mockRenderSelectPlugin = true;
      mockRequestChartData.mockResolvedValue([
        {
          data: [{ country: 'US' }, { country: 'CA' }],
          colnames: ['country'],
          coltypes: [1],
        },
      ]);
      change = jest.fn();
      renderFilterValue({ filter, onFilterSelectionChange: change });
      await waitFor(() =>
        expect(change).toHaveBeenCalledWith(
          filter,
          expect.objectContaining({
            filterState: expect.objectContaining({ value: ['US'] }),
          }),
        ),
      );
    } else {
      change = await emitFromPlugin(filter, mask);
    }
    const emitted: DataMask = change.mock.lastCall[1];
    const result = getFormDataWithExtraFilters({
      chart: {
        id: 99,
        form_data: {
          datasource: '3__semantic_view',
          viz_type: 'table',
          semantic_selection_version: 'cube-member-id-v1',
        },
      },
      chartConfiguration: {},
      filters: {},
      sliceId: 99,
      nativeFilters: { [filter.id]: { ...filter, chartsInScope: [99] } },
      dataMask: { [filter.id]: { id: filter.id, ...emitted } },
      extraControls: {},
      allSliceIds: [99],
    });
    expect(result.extra_form_data?.filters ?? []).toEqual([]);
    expect(
      buildQueryObject({
        extra_form_data: result.extra_form_data,
        semantic_selection_version: result.semantic_selection_version,
        datasource: '3__semantic_view',
        viz_type: 'table',
      }).extras?.semantic_selection_version,
    ).toBe('cube-member-id-v1');
  },
);

test.each([
  ['never initialized', 'filter_select', undefined],
  ['Clear all select', 'filter_select', null],
  ['empty select', 'filter_select', []],
  ['Clear all range', 'filter_range', [null, null]],
])(
  '%s empty state is not a legacy saved selection',
  async (_label, filterType, value) => {
    mockRequestChartData.mockResolvedValue([{ data: [] }]);
    const filter = {
      ...createMockFilter({
        filterType,
        targets: [
          {
            datasetId: 7,
            datasourceType: DatasourceType.SemanticView,
            column: { name: 'Orders.status' },
            semantic_selection_version: 'member-id-v1',
          },
        ],
      }),
      dataMask: { filterState: { value }, extraFormData: {} },
    };
    renderFilterValue({ filter });
    expect(
      screen.queryByText('Reselect saved filter values'),
    ).not.toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId('mock-super-chart')).toBeInTheDocument(),
    );
  },
);

test('nonempty unversioned saved values still require reset', () => {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  const filter = {
    ...createMockFilter({
      targets: [
        {
          datasetId: 7,
          datasourceType: DatasourceType.SemanticView,
          column: { name: 'Orders.status' },
          semantic_selection_version: 'member-id-v1',
        },
      ],
    }),
    dataMask: { filterState: { value: ['legacy'] }, extraFormData: {} },
  };
  renderFilterValue({ filter });
  expect(screen.getByText('Reselect saved filter values')).toBeInTheDocument();
});

test.each([
  { value: '' },
  { value: [0] },
  { value: { key: 'legacy' } },
  { value: [null, 5], filterType: 'filter_range' },
  { value: [5, null], filterType: 'filter_range' },
  {
    value: [null, null],
    filterType: 'filter_range',
    extraFormData: {
      filters: [{ col: 'Orders.amount', op: '>' as const, val: 5 }],
    },
  },
  { value: 0 },
  { value: false },
  { value: [null] },
  { value: [null, null], filterType: 'filter_select' },
  {
    value: null,
    extraFormData: {
      filters: [{ col: 'Orders.status', op: 'IN' as const, val: ['AIR'] }],
    },
  },
  {
    value: null,
    extraFormData: { custom_form_data: { groupby: ['Orders.status'] } },
  },
  {
    value: null,
    extraFormData: {
      semantic_selection_sources: [
        { datasource: '7__semantic_view', version: 'old' },
      ],
    },
  },
  {
    value: [],
    extraFormData: {
      semantic_selection_sources: [
        { datasource: '8__semantic_view', version: 'member-id-v1' },
      ],
    },
  },
])(
  'empty-looking or genuine legacy selection still warns: %j',
  ({ value, extraFormData = {}, filterType = 'filter_select' }) => {
    mockRequestChartData.mockResolvedValue([{ data: [] }]);
    renderFilterValue({
      filter: {
        ...createMockFilter({
          filterType,
          targets: [
            {
              datasetId: 7,
              datasourceType: DatasourceType.SemanticView,
              column: { name: 'Orders.status' },
              semantic_selection_version: 'member-id-v1',
            },
          ],
        }),
        dataMask: { filterState: { value }, extraFormData },
      },
    });
    expect(
      screen.getByText('Reselect saved filter values'),
    ).toBeInTheDocument();
  },
);

test.each([undefined, 'member-id-v1'])(
  'an unmounted clear has the same chart-side provenance as plugin emission (version %s)',
  async version => {
    const filter = createMockFilter({
      targets: [
        {
          datasetId: 3,
          datasourceType: DatasourceType.SemanticView,
          semantic_selection_version: version,
          column: { name: 'Orders.status' },
        },
      ],
    });
    const empty: DataMask = { filterState: { value: null }, extraFormData: {} };
    const beforeMount = withNativeFilterProvenance(
      empty,
      filter.filterType,
      filter.targets[0],
    );
    expect(mockSuperChartProps).not.toHaveBeenCalled();
    const onChange = await emitFromPlugin(filter, empty);
    const mounted: DataMask = onChange.mock.lastCall![1];
    expect(beforeMount).toEqual(mounted);
    expect(beforeMount.extraFormData?.semantic_selection_sources).toEqual([
      { datasource: '3__semantic_view', version: version ?? null },
    ]);
    for (const [datasource, chartVersion] of [
      ['3__semantic_view', 'member-id-v1'],
      ['4__semantic_view', 'member-id-v1'],
      ['3__semantic_view', 'another-version'],
    ]) {
      for (const mask of [beforeMount, mounted]) {
        expect(
          buildQueryObject({
            datasource,
            viz_type: 'table',
            semantic_selection_version: chartVersion,
            extra_form_data: mergeExtraFormData({}, mask.extraFormData),
          }).extras?.semantic_selection_version,
        ).toBe(
          datasource === '3__semantic_view' && version === chartVersion
            ? chartVersion
            : 'unverified-external-selections',
        );
      }
    }
  },
);

test('uses the configured HTTP timeout for filter options', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);
  renderFilterValue(
    {},
    { common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 12 } } },
  );
  await waitFor(() => expect(mockRequestChartData).toHaveBeenCalled());
  expect(mockRequestChartData).toHaveBeenLastCalledWith(
    expect.objectContaining({
      requestParams: expect.objectContaining({ timeout: 12000 }),
    }),
  );
});

test.each([
  ['timeout', { statusText: 'timeout', timeout: 12000 }],
  ['network error', new TypeError('Failed to fetch')],
  ['server error', { status: 502, statusText: 'Bad Gateway' }],
])('retries unchanged filter options after a %s', async (_name, error) => {
  mockRequestChartData
    .mockRejectedValueOnce(error)
    .mockResolvedValueOnce([{ data: [{ country: 'US' }] }]);
  renderFilterValue();
  const retry = await screen.findByRole('button', { name: 'Retry filter' });
  expect(mockRequestChartData).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('status')).not.toBeInTheDocument();
  await userEvent.click(retry);
  await screen.findByTestId('mock-super-chart');
  expect(mockRequestChartData).toHaveBeenCalledTimes(2);
  expect(mockRequestChartData.mock.calls[1][0].formData).toEqual(
    mockRequestChartData.mock.calls[0][0].formData,
  );
  expect(
    screen.queryByRole('button', { name: 'Retry filter' }),
  ).not.toBeInTheDocument();
});

test('shows loading during a retry and allows another retry after failure', async () => {
  let rejectRetry: (error: Error) => void = () => {};
  mockRequestChartData
    .mockRejectedValueOnce(new TypeError('Failed to fetch'))
    .mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectRetry = reject;
        }),
    )
    .mockResolvedValueOnce([{ data: [{ country: 'US' }] }]);
  renderFilterValue();
  await userEvent.click(
    await screen.findByRole('button', { name: 'Retry filter' }),
  );
  expect(screen.getByRole('status')).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Retry filter' }),
  ).not.toBeInTheDocument();
  rejectRetry(new TypeError('Failed to fetch'));
  const retry = await screen.findByRole('button', { name: 'Retry filter' });
  expect(mockRequestChartData).toHaveBeenCalledTimes(2);
  await userEvent.click(retry);
  await screen.findByTestId('mock-super-chart');
  expect(mockRequestChartData).toHaveBeenCalledTimes(3);
});

test('preserves an explicitly disabled request timeout', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);
  renderFilterValue(
    {},
    { common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 0 } } },
  );
  await waitFor(() => expect(mockRequestChartData).toHaveBeenCalled());
  expect(mockRequestChartData).toHaveBeenLastCalledWith(
    expect.objectContaining({
      requestParams: expect.objectContaining({ timeout: 0 }),
    }),
  );
});

test.each([false, true])(
  'a failed pending auto-select fetch settles so descendants can fetch (required: %s)',
  async enableEmptyFilter => {
    mockUseTransitiveParentIds.mockReturnValue([]);
    mockUseFilterDependencies.mockReturnValue({});
    mockRequestChartData.mockRejectedValue(new TypeError('Failed to fetch'));
    const onFilterSelectionChange = jest.fn();
    renderFilterValue({
      filter: {
        ...createMockFilter({
          controlValues: { autoSelectSingleValue: true, enableEmptyFilter },
        }),
        dataMask: { filterState: { autoSelectPending: true } },
      },
      onFilterSelectionChange,
    });
    await screen.findByText('Network error');
    expect(onFilterSelectionChange).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        filterState: expect.objectContaining({
          value: null,
          autoSelectPending: undefined,
          autoSelectEvaluated: true,
        }),
      }),
    );
    expect(onFilterSelectionChange.mock.lastCall[1].extraFormData).toEqual(
      getSelectExtraFormData('country', null, enableEmptyFilter),
    );
  },
);

test.each([
  [false, false, false],
  [true, false, true],
  [true, true, false],
])(
  'a failed requiredFirst fetch settles on null so the dashboard can render (required: %s, inverse: %s)',
  async (enableEmptyFilter, inverseSelection, blocksCharts) => {
    mockUseTransitiveParentIds.mockReturnValue([]);
    mockUseFilterDependencies.mockReturnValue({});
    mockRequestChartData.mockRejectedValue({
      status: 403,
      statusText: 'Forbidden',
    });
    const onFilterSelectionChange = jest.fn();
    renderFilterValue({
      filter: createMockFilter({
        requiredFirst: true,
        controlValues: {
          defaultToFirstItem: true,
          enableEmptyFilter,
          inverseSelection,
        },
      }),
      onFilterSelectionChange,
    });
    await screen.findByRole('button', { name: 'Retry filter' });
    expect(onFilterSelectionChange).toHaveBeenCalledTimes(1);
    expect(onFilterSelectionChange).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        extraFormData: getSelectExtraFormData('country', null, blocksCharts),
        filterState: { value: null },
      }),
    );
  },
);

test.each([
  ['a requiredFirst filter that has a value', true, ['US']],
  ['a filter without requiredFirst', false, undefined],
])(
  'a failed fetch leaves the selection of %s alone',
  async (_scenario, requiredFirst, value) => {
    mockUseTransitiveParentIds.mockReturnValue([]);
    mockUseFilterDependencies.mockReturnValue({});
    mockRequestChartData.mockRejectedValue({
      status: 403,
      statusText: 'Forbidden',
    });
    const onFilterSelectionChange = jest.fn();
    renderFilterValue({
      filter: {
        ...createMockFilter({ requiredFirst }),
        dataMask: { filterState: { value } },
      },
      onFilterSelectionChange,
    });
    await screen.findByRole('button', { name: 'Retry filter' });
    expect(onFilterSelectionChange).not.toHaveBeenCalled();
  },
);

test('Retry unsets the null that a failed requiredFirst fetch set', async () => {
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({});
  mockRequestChartData.mockRejectedValue({
    status: 403,
    statusText: 'Forbidden',
  });
  const filter = createMockFilter({
    requiredFirst: true,
    controlValues: { defaultToFirstItem: true },
  });
  const onFilterSelectionChange = jest.fn((_filter, dataMask) => {
    filter.dataMask = dataMask;
  });
  renderFilterValue({ filter, onFilterSelectionChange });
  const retry = await screen.findByRole('button', { name: 'Retry filter' });
  expect(filter.dataMask?.filterState?.value).toBeNull();

  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);
  await userEvent.click(retry);

  await waitFor(() =>
    expect(onFilterSelectionChange.mock.calls[1]?.[1]).toEqual(
      expect.objectContaining({
        extraFormData: {},
        filterState: { value: undefined },
      }),
    ),
  );
});

test('a refresh that loads the options unsets the null a failed requiredFirst fetch set', async () => {
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({});
  mockRequestChartData
    .mockRejectedValueOnce({ status: 500, statusText: 'Server Error' })
    .mockResolvedValue([{ data: [{ country: 'US' }] }]);
  const filter = createMockFilter({
    requiredFirst: true,
    controlValues: { defaultToFirstItem: true },
  });
  const onFilterSelectionChange = jest.fn((_filter, dataMask) => {
    filter.dataMask = dataMask;
  });
  const initialState = getDefaultStoreState();
  const store = createStore(
    (state: typeof initialState = initialState, action: { type: string }) => ({
      ...state,
      dashboardState: {
        ...state.dashboardState,
        ...dashboardStateReducer(state.dashboardState, action),
      },
    }),
  );
  render(
    <Provider store={store}>
      <FilterValue
        {...defaultProps}
        filter={filter}
        onFilterSelectionChange={onFilterSelectionChange}
      />
    </Provider>,
  );
  await screen.findByRole('button', { name: 'Retry filter' });
  expect(filter.dataMask?.filterState?.value).toBeNull();

  act(() => {
    store.dispatch(onFiltersRefresh(false));
  });

  expect(await screen.findByTestId('mock-super-chart')).toBeInTheDocument();
  expect(filter.dataMask?.filterState?.value).toBeUndefined();
});

test('guard: waits on the initial evaluation of an auto-select parent', async () => {
  mockRequestChartData.mockResolvedValue([{ data: [] }]);
  mockUseTransitiveParentIds.mockReturnValue(['NATIVE_FILTER-PARENT']);
  mockUseFilterDependencies.mockReturnValue({});
  renderFilterValue(
    {
      filter: guardChildFilter,
      dataMaskSelected: {
        'NATIVE_FILTER-PARENT': { filterState: {}, extraFormData: {} },
      },
    },
    stateWithAutoSelectParent,
  );
  await act(async () => {});
  expect(mockRequestChartData).not.toHaveBeenCalled();
});

test('an earlier scope error does not settle a newly pending automatic selection', async () => {
  mockRenderSelectPlugin = true;
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({});
  let resolveNew: (
    data: {
      data: { country: string }[];
      colnames: string[];
      coltypes: number[];
    }[],
  ) => void = () => {};
  mockRequestChartData
    .mockRejectedValueOnce(new TypeError('Failed to fetch'))
    .mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolveNew = resolve;
        }),
    );
  const onFilterSelectionChange = jest.fn();
  const filter = {
    ...createMockFilter({ controlValues: { autoSelectSingleValue: true } }),
    dataMask: { filterState: { value: null } },
  };
  const store = mockStore(getDefaultStoreState());
  const { rerender } = render(
    <Provider store={store}>
      <FilterValue
        {...defaultProps}
        filter={filter}
        onFilterSelectionChange={onFilterSelectionChange}
      />
    </Provider>,
  );
  await screen.findByText('Network error');
  onFilterSelectionChange.mockClear();
  mockUseFilterDependencies.mockReturnValue({
    filters: [{ col: 'region', op: 'IN', val: ['new'] }],
  });
  rerender(
    <Provider store={store}>
      <FilterValue
        {...defaultProps}
        filter={{
          ...filter,
          dataMask: { filterState: { autoSelectPending: true } },
        }}
        onFilterSelectionChange={onFilterSelectionChange}
      />
    </Provider>,
  );
  await waitFor(() => expect(mockRequestChartData).toHaveBeenCalledTimes(2));
  expect(
    onFilterSelectionChange.mock.calls.every(
      ([, mask]) =>
        mask.filterState?.value === undefined &&
        mask.filterState?.autoSelectPending,
    ),
  ).toBe(true);
  await act(async () => {
    resolveNew([
      { data: [{ country: 'US' }], colnames: ['country'], coltypes: [1] },
    ]);
  });
  await waitFor(() =>
    expect(onFilterSelectionChange).toHaveBeenLastCalledWith(
      expect.anything(),
      expect.objectContaining({
        filterState: expect.objectContaining({
          value: ['US'],
          autoSelected: true,
        }),
      }),
    ),
  );
});

test('an out-of-view auto-select ancestor initializes for its descendants', async () => {
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({});
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);
  const filter = createMockFilter({
    controlValues: {
      autoSelectSingleValue: true,
      defaultToFirstItem: false,
    },
  });
  renderFilterValue(
    { filter, inView: false },
    {
      nativeFilters: {
        filters: {
          [filter.id]: filter,
          child: createMockFilter({
            id: 'child',
            cascadeParentIds: [filter.id],
          }),
        },
      },
    },
  );
  await waitFor(() => expect(mockRequestChartData).toHaveBeenCalledTimes(1));
  expect(screen.getByTestId('mock-super-chart')).toBeInTheDocument();
});

test('an out-of-view first-item ancestor initializes for its descendants', async () => {
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({});
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'US' }] }]);
  const filter = createMockFilter({
    controlValues: {
      autoSelectSingleValue: false,
      defaultToFirstItem: true,
    },
  });
  renderFilterValue(
    { filter, inView: false },
    {
      nativeFilters: {
        filters: {
          [filter.id]: filter,
          child: createMockFilter({
            id: 'child',
            cascadeParentIds: [filter.id],
          }),
        },
      },
    },
  );
  await waitFor(() => expect(mockRequestChartData).toHaveBeenCalledTimes(1));
  expect(screen.getByTestId('mock-super-chart')).toBeInTheDocument();
});

test('an out-of-view automatic leaf retains lazy initialization', async () => {
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({});
  const filter = createMockFilter({
    controlValues: { autoSelectSingleValue: true },
  });
  renderFilterValue({ filter, inView: false });
  await act(async () => {});
  expect(mockRequestChartData).not.toHaveBeenCalled();
});

test.each(['success', 'error'])(
  'a superseded in-flight scope %s cannot settle the new scope',
  async outcome => {
    mockUseTransitiveParentIds.mockReturnValue([]);
    mockUseFilterDependencies.mockReturnValue({});
    let finishOld: () => void = () => {};
    let finishNew: () => void = () => {};
    mockRequestChartData
      .mockImplementationOnce(
        () =>
          new Promise((resolve, reject) => {
            finishOld = () =>
              outcome === 'error'
                ? reject(new TypeError('Failed to fetch'))
                : resolve([{ data: [{ country: 'old' }] }]);
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise(resolve => {
            finishNew = () => resolve([{ data: [{ country: 'new' }] }]);
          }),
      );
    const filter = {
      ...createMockFilter({ controlValues: { autoSelectSingleValue: true } }),
      dataMask: { filterState: { autoSelectPending: true } },
    };
    const onFilterSelectionChange = jest.fn();
    const store = mockStore(getDefaultStoreState());
    const { rerender } = render(
      <Provider store={store}>
        <FilterValue
          {...defaultProps}
          filter={filter}
          onFilterSelectionChange={onFilterSelectionChange}
        />
      </Provider>,
    );
    mockUseFilterDependencies.mockReturnValue({
      filters: [{ col: 'region', op: 'IN', val: ['new'] }],
    });
    rerender(
      <Provider store={store}>
        <FilterValue
          {...defaultProps}
          filter={{ ...filter }}
          onFilterSelectionChange={onFilterSelectionChange}
        />
      </Provider>,
    );
    await act(async () => {
      finishOld();
    });
    await waitFor(() => expect(mockRequestChartData).toHaveBeenCalledTimes(2));
    expect(onFilterSelectionChange).not.toHaveBeenCalled();
    expect(
      mockSuperChartProps.mock.calls.some(([props]) =>
        JSON.stringify(props.queriesData).includes('old'),
      ),
    ).toBe(false);
    await act(async () => {
      finishNew();
    });
    expect(screen.getByTestId('mock-super-chart')).toHaveAttribute(
      'data-queries',
      JSON.stringify([{ data: [{ country: 'new' }] }]),
    );
  },
);

test('a current-scope failure preserves a selection made while loading', async () => {
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({});
  let rejectRequest: () => void = () => {};
  mockRequestChartData.mockImplementation(
    () =>
      new Promise((_resolve, reject) => {
        rejectRequest = () => reject(new TypeError('Failed to fetch'));
      }),
  );
  const filter = {
    ...createMockFilter({ controlValues: { autoSelectSingleValue: true } }),
    dataMask: { filterState: {} },
  };
  const onFilterSelectionChange = jest.fn();
  const store = mockStore(getDefaultStoreState());
  const { rerender } = render(
    <Provider store={store}>
      <FilterValue
        {...defaultProps}
        filter={filter}
        onFilterSelectionChange={onFilterSelectionChange}
      />
    </Provider>,
  );
  rerender(
    <Provider store={store}>
      <FilterValue
        {...defaultProps}
        filter={{ ...filter, dataMask: { filterState: { value: ['chosen'] } } }}
        onFilterSelectionChange={onFilterSelectionChange}
      />
    </Provider>,
  );
  await act(async () => {
    rejectRequest();
  });
  await screen.findByText('Network error');
  expect(onFilterSelectionChange).not.toHaveBeenCalled();
});

// The two-signal contract the re-initialization rests on: while the rows on
// hand are not the ones the current request asks for, the latch is held here
// and the plugin is told only that a re-initialization is *pending* -- which
// is what has it drop its view state, including any server-side search, before
// the request whose rows will decide the default is issued.
//
// This pins the contract, not the behaviour it buys: that a search cannot
// decide whether a default survives is asserted end to end in FilterBar.test.
// A failed request is not covered because an error replaces the control
// entirely, leaving no plugin to resolve anything.
const cascadeChild = createMockFilter({
  id: 'NATIVE_FILTER-1',
  cascadeParentIds: ['NATIVE_FILTER-PARENT'],
});

const forwardedHooks = () =>
  mockSuperChartProps.mock.calls.at(-1)?.[0]?.hooks as
    | { cascadeReinitPending?: number; cascadeReinitTrigger?: number }
    | undefined;

test('reports a re-initialization as pending, not resolved, while the parent clauses it depends on have changed and the new rows have not landed', async () => {
  const change = () => {
    mockUseFilterDependencies.mockReturnValue({
      filters: [{ col: 'country', op: 'IN', val: ['UK'] }],
    });
  };
  const nextFilter = () => cascadeChild;
  {
    mockUseTransitiveParentIds.mockReturnValue([]);
    mockUseFilterDependencies.mockReturnValue({
      filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
    });
    mockRequestChartData.mockResolvedValue([{ data: [{ country: 'USA' }] }]);

    const { rerender } = renderFilterValue({
      filter: cascadeChild,
      cascadeReinitTrigger: 1,
    });

    // The rows that first request returned are the ones it asked for, so the
    // latch is handed on.
    await waitFor(() => {
      expect(forwardedHooks()?.cascadeReinitTrigger).toBe(1);
    });

    // Something about the request changes, and the response is withheld.
    let release: (value: unknown) => void = () => {};
    mockRequestChartData.mockImplementation(
      () =>
        new Promise(resolve => {
          release = resolve;
        }),
    );
    change();

    rerender(
      <Provider store={mockStore(getDefaultStoreState())}>
        <FilterValue
          {...({
            ...defaultProps,
            filter: nextFilter(),
            cascadeReinitTrigger: 1,
          } as unknown as typeof defaultProps)}
        />
      </Provider>,
    );

    await waitFor(() => {
      expect(mockRequestChartData).toHaveBeenCalledTimes(2);
    });
    // The rows still in hand belong to the previous request, so the latch
    // stays here: the filter shows the cleared value the cascade staged.
    expect(forwardedHooks()?.cascadeReinitTrigger).toBeUndefined();
    // ...while the plugin is told a re-initialization is pending, which is
    // what makes it drop its view state now rather than later.
    expect(forwardedHooks()?.cascadeReinitPending).toBe(1);

    await act(async () => {
      release([{ data: [{ country: 'London' }] }]);
    });

    await waitFor(() => {
      expect(forwardedHooks()?.cascadeReinitTrigger).toBe(1);
    });
  }
});

test('holds a re-initialization while the rows on hand came from a searched request', async () => {
  // A searched request only returns what the search matched, so its rows
  // cannot say whether a default is still on offer -- only an unsearched
  // response can, and dropping the search is what asks for one.
  mockUseTransitiveParentIds.mockReturnValue([]);
  mockUseFilterDependencies.mockReturnValue({
    filters: [{ col: 'country', op: 'IN', val: ['UK'] }],
  });
  mockRequestChartData.mockResolvedValue([{ data: [{ country: 'London' }] }]);

  const { rerender } = renderFilterValue({
    filter: createMockFilter({
      ...cascadeChild,
      dataMask: { ownState: { search: 'ab' } },
    }),
    cascadeReinitTrigger: 1,
  });

  await waitFor(() => {
    expect(mockRequestChartData).toHaveBeenCalled();
  });
  // The rows answer the request, but the search is what narrowed them.
  expect(forwardedHooks()?.cascadeReinitTrigger).toBeUndefined();
  expect(forwardedHooks()?.cascadeReinitPending).toBe(1);

  // The plugin drops the search, which asks for the unscoped rows.
  rerender(
    <Provider store={mockStore(getDefaultStoreState())}>
      <FilterValue
        {...({
          ...defaultProps,
          filter: createMockFilter({
            ...cascadeChild,
            dataMask: { ownState: { search: '' } },
          }),
          cascadeReinitTrigger: 1,
        } as unknown as typeof defaultProps)}
      />
    </Provider>,
  );

  await waitFor(() => {
    expect(forwardedHooks()?.cascadeReinitTrigger).toBe(1);
  });
});

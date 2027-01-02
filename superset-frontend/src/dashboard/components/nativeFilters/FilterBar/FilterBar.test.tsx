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
  act,
  createStore,
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import { stateWithoutNativeFilters } from 'spec/fixtures/mockStore';
import reducerIndex from 'spec/helpers/reducerIndex';
import { testWithId } from 'src/utils/testUtils';
import {
  Preset,
  makeApi,
  fetchTimeRange,
  DatasourceType,
} from '@superset-ui/core';
import {
  TimeFilterPlugin,
  SelectFilterPlugin,
  RangeFilterPlugin,
} from 'src/filters/components';
import fetchMock from 'fetch-mock';
import {
  setActiveTabs,
  onFiltersRefresh,
} from 'src/dashboard/actions/dashboardState';
import type { Store } from 'redux';
import { useSelector } from 'react-redux';
import { FilterBarOrientation, RootState } from 'src/dashboard/types';
import { ChartCustomizationPlugins } from 'src/constants';
import { FILTER_BAR_TEST_ID } from './utils';
import FilterBar from '.';
import { FILTERS_CONFIG_MODAL_TEST_ID } from '../FiltersConfigModal/FiltersConfigModal';
import * as dataMaskActions from 'src/dataMask/actions';
import { requestCascadeReinit } from '../utils';
import * as loggerActions from 'src/logger/actions';
import {
  LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECTED,
  LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_CLEARED,
} from 'src/logger/LogUtils';
import {
  holdFilterKeyPublish,
  resetFilterKeyHold,
} from 'src/dashboard/util/sharedFilterStateHold';

jest.useFakeTimers({ advanceTimers: true });

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  makeApi: jest.fn(),
  fetchTimeRange: jest.fn(),
}));

const mockedMakeApi = makeApi as jest.Mock;

const mockedFetchTimeRange = fetchTimeRange as jest.MockedFunction<
  typeof fetchTimeRange
>;

// Register preset once for all tests
class MainPreset extends Preset {
  constructor() {
    super({
      name: 'Legacy charts',
      plugins: [
        new TimeFilterPlugin().configure({ key: 'filter_time' }),
        new SelectFilterPlugin().configure({ key: 'filter_select' }),
        new RangeFilterPlugin().configure({ key: 'filter_range' }),
      ],
    });
  }
}

new MainPreset().register();

fetchMock.get('glob:*/api/v1/dataset/7', {
  description_columns: {},
  id: 1,
  label_columns: { columns: 'Columns', table_name: 'Table Name' },
  result: {
    metrics: [],
    columns: [{ column_name: 'Column A', id: 1 }],
    table_name: 'birth_names',
    id: 1,
  },
  show_columns: ['id', 'table_name'],
});

// Cleanup between tests
beforeEach(() => {
  jest.clearAllMocks();
});

afterEach(() => {
  fetchMock.removeRoute('semantic-clear-chart-data');
  fetchMock.removeRoute('index-create-filter-key');
  fetchMock.removeRoute('index-create-filter-key-2');
  fetchMock.removeRoute('index-update-filter-key');
  window.history.pushState(null, '', '/');
});

const getTestId = testWithId<string>(FILTER_BAR_TEST_ID, true);
const getModalTestId = testWithId<string>(FILTERS_CONFIG_MODAL_TEST_ID, true);

function createClosedBarProps(toggleFiltersBar = jest.fn()) {
  return { filtersOpen: false, toggleFiltersBar };
}

function createOpenedBarProps(toggleFiltersBar = jest.fn()) {
  return { filtersOpen: true, toggleFiltersBar };
}

function createMockApi(filterName = 'Time filter 1') {
  return jest.fn(async data => {
    if (!data?.modified?.length) {
      return { id: 1234, result: [] };
    }
    const filterId = data.modified[0].id;
    return {
      id: 1234,
      result: [
        {
          id: filterId,
          name: filterName,
          filterType: 'filter_time',
          targets: [{ datasetId: 11, column: { name: 'color' } }],
          defaultDataMask: { filterState: { value: null } },
          controlValues: {},
          cascadeParentIds: [],
          scope: { rootPath: ['ROOT_ID'], excluded: [] },
        },
      ],
    };
  });
}

function createFilter(overrides: Record<string, unknown> = {}) {
  const id = (overrides.id as string) || 'test-filter';
  return {
    id,
    name: 'Test Filter',
    filterType: 'filter_select',
    targets: [{ datasetId: 1, column: { name: 'test_column' } }],
    defaultDataMask: { filterState: { value: null }, extraFormData: {} },
    controlValues: {},
    cascadeParentIds: [],
    scope: { rootPath: ['ROOT_ID'], excluded: [] },
    type: 'NATIVE_FILTER',
    description: '',
    chartsInScope: [],
    tabsInScope: [],
    ...overrides,
  };
}

function createDataMask(
  filterId: string,
  value: unknown = undefined,
  extraFormData: Record<string, unknown> = {},
) {
  return {
    id: filterId,
    filterState: { value },
    extraFormData,
  };
}

function createDivider(overrides: Record<string, unknown> = {}) {
  return {
    id: 'NATIVE_FILTER_DIVIDER-1',
    type: 'DIVIDER',
    scope: { rootPath: ['ROOT_ID'], excluded: [] },
    title: 'Select time range',
    description: 'Select year/month etc..',
    chartsInScope: [],
    tabsInScope: [],
    ...overrides,
  };
}

function createStateWithFilter(
  filter: ReturnType<typeof createFilter>,
  dataMask: ReturnType<typeof createDataMask>,
  dashboardInfoOverrides: Record<string, unknown> = {},
) {
  return {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      metadata: {
        native_filter_configuration: [filter],
      },
      ...dashboardInfoOverrides,
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: { [filter.id]: dataMask },
    nativeFilters: {
      filters: { [filter.id]: filter },
      filtersState: {},
    },
  };
}

function setupTimeRangeMocks() {
  const urls = {
    noFilter: 'glob:*/api/v1/time_range/?q=%27No%20filter%27',
    lastDay: 'glob:*/api/v1/time_range/?q=%27Last%20day%27',
    lastWeek: 'glob:*/api/v1/time_range/?q=%27Last%20week%27',
    currentMonth: 'glob:*/api/v1/time_range/?q=%27Current%20month%27',
  };

  fetchMock.removeRoute(urls.noFilter);
  fetchMock.get(
    urls.noFilter,
    { result: { since: '', until: '', timeRange: 'No filter' } },
    { name: urls.noFilter },
  );

  fetchMock.removeRoute(urls.lastDay);
  fetchMock.get(
    urls.lastDay,
    {
      result: {
        since: '2021-04-13T00:00:00',
        until: '2021-04-14T00:00:00',
        timeRange: 'Last day',
      },
    },
    { name: urls.lastDay },
  );

  fetchMock.removeRoute(urls.lastWeek);
  fetchMock.get(
    urls.lastWeek,
    {
      result: {
        since: '2021-04-07T00:00:00',
        until: '2021-04-14T00:00:00',
        timeRange: 'Last week',
      },
    },
    { name: urls.lastWeek },
  );

  fetchMock.removeRoute(urls.currentMonth);
  fetchMock.get(
    urls.currentMonth,
    {
      result: {
        since: '2021-04-01T00:00:00',
        until: '2021-05-01T00:00:00',
        timeRange: 'Current month',
      },
    },
    { name: urls.currentMonth },
  );
}

function DashboardPage() {
  const dataMask = useSelector((state: RootState) => state.dataMask);
  return <output data-test="dashboard-mask">{JSON.stringify(dataMask)}</output>;
}

function renderFilterBar(
  props: { filtersOpen: boolean; toggleFiltersBar: jest.Mock },
  state?: object,
  store?: Store,
  observeStore = false,
) {
  return render(
    <>
      {observeStore && <DashboardPage />}
      <FilterBar
        orientation={FilterBarOrientation.Vertical}
        verticalConfig={{
          width: 280,
          height: 400,
          offset: 0,
          ...props,
        }}
      />
    </>,
    {
      initialState: state,
      store,
      useDnd: true,
      useRedux: true,
      useRouter: true,
    },
  );
}

function hiddenSemanticCustomization(required = false) {
  return {
    id: 'CHART_CUSTOMIZATION-semantic',
    type: 'CHART_CUSTOMIZATION',
    name: 'Hidden group by',
    filterType: ChartCustomizationPlugins.DynamicGroupBy,
    targets: [{ datasetId: 7, datasourceType: 'semantic_view' }],
    scope: { rootPath: ['ROOT_ID'], excluded: [] },
    controlValues: { enableEmptyFilter: required },
    defaultDataMask: {},
  };
}

test('a hidden semantic display control does not block Apply or enable Clear all', async () => {
  const customization = hiddenSemanticCustomization(true);
  const filter = createFilter({
    id: 'NATIVE_FILTER-visible',
    targets: [{ datasetId: 7, column: { name: 'region' } }],
    chartsInScope: [18],
  });
  const state = {
    ...createStateWithFilter(
      filter,
      createDataMask(filter.id, ['East'], {
        filters: [{ col: 'region', op: 'IN', val: ['East'] }],
      }),
    ),
    dashboardInfo: {
      ...stateWithoutNativeFilters.dashboardInfo,
      metadata: {
        ...stateWithoutNativeFilters.dashboardInfo.metadata,
        native_filter_configuration: [filter],
        chart_customization_config: [customization],
      },
    },
  };
  renderFilterBar(createOpenedBarProps(), state);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  expect(screen.getByTestId(getTestId('clear-button'))).toBeEnabled();
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('clear-button')));
  });
  expect(screen.getByTestId(getTestId('apply-button'))).toBeEnabled();
});

test('a hidden semantic display control does not populate the filter bar', async () => {
  const customization = hiddenSemanticCustomization(true);
  const state = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      ...stateWithoutNativeFilters.dashboardInfo,
      metadata: {
        ...stateWithoutNativeFilters.dashboardInfo.metadata,
        chart_customization_config: [customization],
      },
    },
    dataMask: {
      [customization.id]: createDataMask(customization.id, ['status']),
    },
  };
  renderFilterBar(createOpenedBarProps(), state);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  expect(screen.getByTestId(getTestId('clear-button'))).toBeDisabled();
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
  expect(
    screen.getByText('No global filters are currently added'),
  ).toBeInTheDocument();
});

test('a hidden semantic display control leaves the horizontal bar empty', async () => {
  const customization = hiddenSemanticCustomization();
  render(<FilterBar orientation={FilterBarOrientation.Horizontal} />, {
    initialState: {
      ...stateWithoutNativeFilters,
      dashboardInfo: {
        ...stateWithoutNativeFilters.dashboardInfo,
        metadata: {
          ...stateWithoutNativeFilters.dashboardInfo.metadata,
          chart_customization_config: [customization],
        },
      },
    },
    useDnd: true,
    useRedux: true,
    useRouter: true,
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  expect(
    screen.getByText('No filters are currently added to this dashboard.'),
  ).toBeInTheDocument();
});

test('FilterBar renders without crashing', () => {
  const props = createClosedBarProps();
  const { container } = renderFilterBar(props);
  expect(container).toBeInTheDocument();
});

test('FilterBar renders "Filters and controls" heading', () => {
  const props = createClosedBarProps();
  renderFilterBar(props);
  expect(screen.getByText('Filters and controls')).toBeInTheDocument();
});

test('FilterBar renders "Clear all" button', () => {
  const props = createClosedBarProps();
  renderFilterBar(props);
  expect(screen.getByText('Clear all')).toBeInTheDocument();
});

test('FilterBar renders "Apply filters" button', () => {
  const props = createClosedBarProps();
  renderFilterBar(props);
  expect(screen.getByText('Apply filters')).toBeInTheDocument();
});

test('FilterBar renders collapse icon', () => {
  const props = createClosedBarProps();
  renderFilterBar(props);
  expect(
    screen.getByRole('img', { name: 'vertical-align' }),
  ).toBeInTheDocument();
});

test('FilterBar renders filter icon', () => {
  const props = createClosedBarProps();
  renderFilterBar(props);
  expect(screen.getByRole('img', { name: 'filter' })).toBeInTheDocument();
});

test('FilterBar calls toggleFiltersBar when collapse icon is clicked', async () => {
  const toggleFiltersBar = jest.fn();
  const props = createClosedBarProps(toggleFiltersBar);
  renderFilterBar(props);

  const collapse = screen.getByRole('img', { name: 'vertical-align' });
  expect(toggleFiltersBar).not.toHaveBeenCalled();

  await userEvent.click(collapse);
  expect(toggleFiltersBar).toHaveBeenCalled();
});

test('FilterBar opens when expand button is clicked', async () => {
  const toggleFiltersBar = jest.fn();
  const props = createClosedBarProps(toggleFiltersBar);
  renderFilterBar(props);

  expect(screen.getByTestId(getTestId('filter-icon'))).toBeInTheDocument();
  expect(screen.getByTestId(getTestId('expand-button'))).toBeInTheDocument();

  await userEvent.click(screen.getByTestId(getTestId('collapsable')));
  expect(toggleFiltersBar).toHaveBeenCalledWith(true);
});

test('FilterBar hides edit filter button when user lacks permissions', () => {
  const props = createOpenedBarProps();
  const stateWithoutPermissions = {
    ...stateWithoutNativeFilters,
    dashboardInfo: { metadata: {} },
  };

  renderFilterBar(props, stateWithoutPermissions);

  expect(
    screen.queryByTestId(getTestId('create-filter')),
  ).not.toBeInTheDocument();
});

test('FilterBar closes when collapse button is clicked', async () => {
  const toggleFiltersBar = jest.fn();
  const props = createOpenedBarProps(toggleFiltersBar);
  renderFilterBar(props);

  const collapseButton = screen.getByTestId(getTestId('collapse-button'));
  expect(collapseButton).toBeInTheDocument();

  await userEvent.click(collapseButton);
  expect(toggleFiltersBar).toHaveBeenCalledWith(false);
});

test('FilterBar disables buttons when there are no filters', () => {
  const props = createOpenedBarProps();
  renderFilterBar(props, stateWithoutNativeFilters);

  expect(screen.getByTestId(getTestId('clear-button'))).toBeDisabled();
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
});

test('FilterBar renders dividers with title and description', async () => {
  const props = createOpenedBarProps();
  const divider = createDivider();
  const stateWithDivider = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      ...stateWithoutNativeFilters.dashboardInfo,
      metadata: {
        ...stateWithoutNativeFilters.dashboardInfo.metadata,
        native_filter_configuration: [divider],
      },
    },
    nativeFilters: {
      filters: { [divider.id]: divider },
    },
  };

  renderFilterBar(props, stateWithDivider);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const title = await screen.findByText('Select time range');
  const description = await screen.findByText('Select year/month etc..');

  expect(title.tagName).toBe('H3');
  expect(description.tagName).toBe('P');
  expect(screen.getByTestId(getTestId('clear-button'))).toBeDisabled();
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
});

test('FilterBar apply button is disabled after creating a filter', async () => {
  setupTimeRangeMocks();
  mockedMakeApi.mockReturnValue(createMockApi());

  const props = createOpenedBarProps();
  renderFilterBar(props, stateWithoutNativeFilters);

  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();

  // Simulate add filter flow
  await userEvent.click(screen.getByTestId(getTestId('collapsable')));
  await userEvent.click(screen.getByLabelText('setting'));
  await userEvent.click(screen.getByText('Add or edit filters and controls'));

  // First add a filter via the dropdown (modal now shows empty state by default)
  const dropdownButton = screen.getByTestId('new-item-dropdown-button');
  fireEvent.mouseEnter(dropdownButton);
  const addFilterMenuItem = await screen.findByRole('menuitem', {
    name: /add filter/i,
  });
  fireEvent.click(addFilterMenuItem);

  await userEvent.click(screen.getByText('Value'));
  await userEvent.click(screen.getByText('Time range'));
  await userEvent.type(
    screen.getByTestId(getModalTestId('name-input')),
    'Time filter 1',
  );
  await userEvent.click(screen.getByText('Save'));

  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
});

test('FilterBar renders without errors when filter has required controlValues', () => {
  const props = createOpenedBarProps();
  const filter = createFilter({
    id: 'test-filter',
    controlValues: { enableEmptyFilter: true },
  });
  const dataMask = createDataMask('test-filter', undefined, {});
  const state = createStateWithFilter(filter, dataMask);

  const { container } = renderFilterBar(props, state);
  expect(container).toBeInTheDocument();
});

test('FilterBar does not crash when filter has value but empty extraFormData', async () => {
  const filterId = 'test-filter-auto-apply';
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const props = createOpenedBarProps();

  const filter = createFilter({
    id: filterId,
    requiredFirst: true,
    controlValues: { enableEmptyFilter: true },
    defaultDataMask: {
      filterState: { value: ['value1'] },
      extraFormData: {},
    },
  });

  const dataMask = createDataMask(filterId, ['value1'], {});
  const state = createStateWithFilter(filter, dataMask);

  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(300);
  });

  expect(screen.getByTestId(getTestId('filter-icon'))).toBeInTheDocument();
  expect(screen.getByText('Filters and controls')).toBeInTheDocument();

  // The filter value should not be cleared during initialization
  expect(updateDataMaskSpy).not.toHaveBeenCalled();

  updateDataMaskSpy.mockRestore();
});

test('FilterBar renders correctly when filter has complete extraFormData', async () => {
  const filterId = 'test-filter-complete';
  const props = createOpenedBarProps();
  const filter = createFilter({
    id: filterId,
    controlValues: { enableEmptyFilter: true },
    defaultDataMask: {
      filterState: { value: ['value1'] },
      extraFormData: {
        filters: [{ col: 'test_column', op: 'IN', val: ['value1'] }],
      },
    },
  });
  const dataMask = createDataMask(filterId, ['value1'], {
    filters: [{ col: 'test_column', op: 'IN', val: ['value1'] }],
  });
  const state = createStateWithFilter(filter, dataMask);

  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(100);
  });

  expect(screen.getByTestId(getTestId('filter-icon'))).toBeInTheDocument();
});

test('Clear All stages filter_select clear without dispatching until Apply', async () => {
  const filterId = 'NATIVE_FILTER-clear-select';
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const selectFilter = createFilter({
    id: filterId,
    name: 'Region',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'region' } }],
    defaultDataMask: { filterState: { value: null }, extraFormData: {} },
    chartsInScope: [18],
  });
  const stateWithSelect = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [selectFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [filterId]: createDataMask(filterId, ['East'], {
        filters: [{ col: 'region', op: 'IN', val: ['East'] }],
      }),
    },
    nativeFilters: {
      filters: { [filterId]: selectFilter },
      filtersState: {},
    },
  };

  const props = createOpenedBarProps();
  renderFilterBar(props, stateWithSelect);
  await act(async () => {
    jest.advanceTimersByTime(300);
  });

  const clearBtn = screen.getByTestId(getTestId('clear-button'));
  expect(clearBtn).not.toBeDisabled();
  await act(async () => {
    await userEvent.click(clearBtn);
  });

  // Clear All must not dispatch — staging only
  expect(updateDataMaskSpy).not.toHaveBeenCalled();

  // Apply commits the staged clear
  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  expect(applyBtn).not.toBeDisabled();
  await act(async () => {
    await userEvent.click(applyBtn);
  });
  expect(updateDataMaskSpy).toHaveBeenCalledWith(filterId, {
    id: filterId,
    filterState: { value: null, validateStatus: undefined },
    extraFormData: {},
  });
  updateDataMaskSpy.mockRestore();
});

test('Clear All stages filter_range clear with [null, null], dispatched on Apply', async () => {
  fetchMock.post(
    'glob:*/api/v1/chart/data',
    {
      result: [{ data: [{ min: 0, max: 100 }] }],
    },
    { name: 'range-clear-chart-data' },
  );
  const filterId = 'NATIVE_FILTER-clear-range';
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const rangeFilter = createFilter({
    id: filterId,
    name: 'Age',
    filterType: 'filter_range',
    targets: [{ datasetId: 7, column: { name: 'age' } }],
    defaultDataMask: { filterState: { value: null }, extraFormData: {} },
    chartsInScope: [18],
  });
  const stateWithRange = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [rangeFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [filterId]: createDataMask(filterId, [10, 50], {
        filters: [{ col: 'age', op: '>=', val: 10 }],
      }),
    },
    nativeFilters: {
      filters: { [filterId]: rangeFilter },
      filtersState: {},
    },
  };

  const props = createOpenedBarProps();
  renderFilterBar(props, stateWithRange);
  await act(async () => {
    jest.advanceTimersByTime(300);
  });

  const clearBtn = screen.getByTestId(getTestId('clear-button'));
  expect(clearBtn).not.toBeDisabled();
  await act(async () => {
    await userEvent.click(clearBtn);
  });

  expect(updateDataMaskSpy).not.toHaveBeenCalled();

  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  await act(async () => {
    await userEvent.click(applyBtn);
  });
  expect(updateDataMaskSpy).toHaveBeenCalledWith(filterId, {
    id: filterId,
    filterState: { value: [null, null], validateStatus: undefined },
    extraFormData: {},
  });
  // Scope the catch-all chart/data mock to this test: fetch-mock matches
  // routes in declaration order, so an unscoped route here would shadow the
  // mocks declared by the tests that follow.
  fetchMock.removeRoute('range-clear-chart-data');
  updateDataMaskSpy.mockRestore();
});

test('Clear All + Apply only dispatches for filters present in dataMask', async () => {
  const idInMask = 'NATIVE_FILTER-has-value';
  const idNotInMask = 'NATIVE_FILTER-no-value';
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const filterInMask = createFilter({
    id: idInMask,
    name: 'A',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'x' } }],
    chartsInScope: [18],
  });
  const filterNotInMask = createFilter({
    id: idNotInMask,
    name: 'B',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'x' } }],
    chartsInScope: [18],
  });
  const stateWithTwoFilters = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [filterInMask, filterNotInMask],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [idInMask]: createDataMask(idInMask, ['v'], {
        filters: [{ col: 'x', op: 'IN', val: ['v'] }],
      }),
    },
    nativeFilters: {
      filters: {
        [idInMask]: filterInMask,
        [idNotInMask]: filterNotInMask,
      },
      filtersState: {},
    },
  };

  const props = createOpenedBarProps();
  renderFilterBar(props, stateWithTwoFilters);
  await act(async () => {
    jest.advanceTimersByTime(300);
  });

  const clearBtn = screen.getByTestId(getTestId('clear-button'));
  await act(async () => {
    await userEvent.click(clearBtn);
  });
  expect(updateDataMaskSpy).not.toHaveBeenCalled();

  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  await act(async () => {
    await userEvent.click(applyBtn);
  });
  expect(updateDataMaskSpy).toHaveBeenCalledTimes(1);
  expect(updateDataMaskSpy).toHaveBeenCalledWith(idInMask, {
    id: idInMask,
    filterState: { value: null, validateStatus: undefined },
    extraFormData: {},
  });
  updateDataMaskSpy.mockRestore();
});

test('a viewer can restore the selected default and apply it separately', async () => {
  const id = 'NATIVE_FILTER-restore';
  const defaultDataMask = {
    filterState: { value: ['East'] },
    extraFormData: {
      filters: [{ col: 'test_column', op: 'IN', val: ['East'] }],
    },
  };
  const filter = createFilter({
    id,
    defaultDataMask,
    targets: [{ datasetId: 7, column: { name: 'test_column' } }],
    chartsInScope: [18],
  });
  const state = createStateWithFilter(
    filter,
    createDataMask(id, ['East'], defaultDataMask.extraFormData),
    { dash_edit_perm: false },
  );
  fetchMock.post(
    'glob:*/api/v1/chart/data',
    {
      result: [
        {
          data: [{ test_column: 'East' }],
          colnames: ['test_column'],
          coltypes: [1],
        },
      ],
    },
    { name: 'restore-chart-data' },
  );
  const store: Store = createStore(state, reducerIndex);
  const appliedMask = () => (store.getState() as RootState).dataMask[id];
  renderFilterBar(createOpenedBarProps(), undefined, store);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  expect(await screen.findByTitle('East')).toBeVisible();

  const apply = screen.getByTestId(getTestId('apply-button'));
  await userEvent.click(screen.getByTestId(getTestId('clear-button')));
  await userEvent.click(apply);
  await waitFor(() => expect(appliedMask().filterState?.value).toBeNull());
  expect(screen.queryByTitle('East')).not.toBeInTheDocument();

  await userEvent.click(screen.getByTestId('filterbar-orientation-icon'));
  expect(screen.getAllByRole('menuitem')).toHaveLength(1);
  await userEvent.click(
    screen.getByRole('menuitem', { name: 'Restore default values' }),
  );
  expect(await screen.findByTitle('East')).toBeVisible();
  expect(apply).toBeEnabled();
  expect(appliedMask().filterState?.value).toBeNull();

  await userEvent.click(apply);
  await waitFor(() => expect(appliedMask()).toMatchObject(defaultDataMask));
  fetchMock.removeRoute('restore-chart-data');
});

test('Clear All in horizontal bar does not re-apply default values', async () => {
  fetchMock.post(
    'glob:*/api/v1/chart/data',
    {
      result: [
        {
          data: [{ test_column: 'East' }, { test_column: 'West' }],
          colnames: ['test_column'],
          coltypes: [1],
        },
      ],
    },
    { name: 'horizontal-clear-chart-data' },
  );
  const filterId = 'NATIVE_FILTER-horizontal-default';
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const filterWithDefault = createFilter({
    id: filterId,
    name: 'Region',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'test_column' } }],
    defaultDataMask: {
      filterState: { value: ['East'] },
      extraFormData: {
        filters: [{ col: 'test_column', op: 'IN', val: ['East'] }],
      },
    },
    chartsInScope: [18],
  });
  const stateHorizontal = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Horizontal,
      metadata: {
        native_filter_configuration: [filterWithDefault],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [filterId]: createDataMask(filterId, ['East'], {
        filters: [{ col: 'test_column', op: 'IN', val: ['East'] }],
      }),
    },
    nativeFilters: {
      filters: { [filterId]: filterWithDefault },
      filtersState: {},
    },
  };

  render(<FilterBar orientation={FilterBarOrientation.Horizontal} />, {
    initialState: stateHorizontal,
    useDnd: true,
    useRedux: true,
    useRouter: true,
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const clearBtn = screen.getByTestId(getTestId('clear-button'));
  expect(clearBtn).not.toBeDisabled();
  await act(async () => {
    await userEvent.click(clearBtn);
  });
  // Let the clear-all trigger round-trip through the filter plugin
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // The staged clear must survive the trigger completing: the default value
  // must not be re-applied and Apply must stay enabled
  expect(updateDataMaskSpy).not.toHaveBeenCalled();
  expect(screen.queryByTitle('East')).not.toBeInTheDocument();
  expect(screen.getByTestId(getTestId('apply-button'))).not.toBeDisabled();
  updateDataMaskSpy.mockRestore();
});

test('Clear All in vertical bar lets the same value be re-selected afterwards', async () => {
  // Vertical counterpart to the horizontal regression test above (issue
  // #44530). `Vertical.tsx` used to destructure `clearAllTriggers`/
  // `onClearAllComplete` without ever forwarding them to `FilterControls`
  // (they were also missing from the `filterControls` `useMemo` deps), so
  // filter plugins never received the clear-all trigger and their local
  // `useImmerReducer` state stayed pinned to the last selection. The
  // plugin's reducer discards any action whose new state stringifies equal
  // to that pinned state, so re-selecting the value that Clear All removed
  // was a silent no-op: Apply never re-enabled. Without the forwarding
  // this test fails on the last assertion.
  fetchMock.post(
    'glob:*/api/v1/chart/data',
    {
      result: [
        {
          data: [{ test_column: 'East' }, { test_column: 'West' }],
          colnames: ['test_column'],
          coltypes: [1],
        },
      ],
    },
    { name: 'vertical-clear-chart-data' },
  );
  const filterId = 'NATIVE_FILTER-vertical-reselect';
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const filterWithDefault = createFilter({
    id: filterId,
    name: 'Region',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'test_column' } }],
    defaultDataMask: {
      filterState: { value: ['East'] },
      extraFormData: {
        filters: [{ col: 'test_column', op: 'IN', val: ['East'] }],
      },
    },
    chartsInScope: [18],
  });
  const stateVertical = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [filterWithDefault],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [filterId]: createDataMask(filterId, ['East'], {
        filters: [{ col: 'test_column', op: 'IN', val: ['East'] }],
      }),
    },
    nativeFilters: {
      filters: { [filterId]: filterWithDefault },
      filtersState: {},
    },
  };

  const props = createOpenedBarProps();
  renderFilterBar(props, stateVertical);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Clear all, let the clear-all trigger round-trip through the plugin,
  // and commit the clear with Apply
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('clear-button')));
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });
  expect(updateDataMaskSpy).toHaveBeenCalledWith(
    filterId,
    expect.objectContaining({
      filterState: expect.objectContaining({ value: null }),
      extraFormData: {},
    }),
  );
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();

  // Re-select the very value Clear All removed: the forwarded trigger must
  // have reset the plugin's local state, so the selection reaches the
  // FilterBar as pending and Apply becomes enabled again.
  await act(async () => {
    await userEvent.click(screen.getByRole('combobox'));
  });
  const eastOption = await screen.findByRole('option', { name: 'East' });
  await act(async () => {
    await userEvent.click(eastOption);
  });
  await act(async () => {
    jest.advanceTimersByTime(300);
  });

  expect(screen.getByTestId(getTestId('apply-button'))).not.toBeDisabled();
  updateDataMaskSpy.mockRestore();
  fetchMock.removeRoute('vertical-clear-chart-data');
});

test.each([false, true])(
  'FilterBar Clear All preserves scope and datasource rules (semantic: %s)',
  async semantic => {
    const inScopeFilterId = 'NATIVE_FILTER-in-scope';
    const outOfScopeRequiredFilterId = 'NATIVE_FILTER-out-of-scope-required';
    const outOfScopeNonRequiredFilterId =
      'NATIVE_FILTER-out-of-scope-non-required';
    const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');

    const dashboardLayoutWithTabs = {
      ROOT_ID: { id: 'ROOT_ID', type: 'ROOT', children: ['TABS-1'] },
      'TABS-1': {
        id: 'TABS-1',
        type: 'TABS',
        children: ['TAB-active', 'TAB-inactive'],
      },
      'TAB-active': {
        id: 'TAB-active',
        type: 'TAB',
        children: ['CHART_ROW-1'],
        meta: { text: 'Active Tab' },
        parents: ['ROOT_ID', 'TABS-1'],
      },
      'TAB-inactive': {
        id: 'TAB-inactive',
        type: 'TAB',
        children: ['CHART_ROW-2'],
        meta: { text: 'Inactive Tab' },
        parents: ['ROOT_ID', 'TABS-1'],
      },
      'CHART_ROW-1': {
        id: 'CHART_ROW-1',
        type: 'CHART',
        meta: { chartId: 1 },
        parents: ['ROOT_ID', 'TABS-1', 'TAB-active'],
      },
      'CHART_ROW-2': {
        id: 'CHART_ROW-2',
        type: 'CHART',
        meta: { chartId: 2 },
        parents: ['ROOT_ID', 'TABS-1', 'TAB-inactive'],
      },
    };

    const inScopeFilter = createFilter({
      id: inScopeFilterId,
      name: 'In Scope Filter',
      targets: [
        {
          datasetId: 1,
          ...(semantic ? { datasourceType: DatasourceType.SemanticView } : {}),
          column: { name: 'column1' },
        },
      ],
      controlValues: { enableEmptyFilter: false },
      chartsInScope: [1],
      tabsInScope: ['TAB-active'],
    });

    const outOfScopeRequiredFilter = createFilter({
      id: outOfScopeRequiredFilterId,
      name: 'Out of Scope Required Filter',
      targets: [
        {
          datasetId: 1,
          ...(semantic
            ? {
                datasourceType: DatasourceType.SemanticView,
                semantic_selection_version: 'member-id-v1',
              }
            : {}),
          column: { name: 'column2' },
        },
      ],
      controlValues: { enableEmptyFilter: true },
      chartsInScope: [2],
      tabsInScope: ['TAB-inactive'],
    });

    const outOfScopeNonRequiredFilter = createFilter({
      id: outOfScopeNonRequiredFilterId,
      name: 'Out of Scope Non-Required Filter',
      targets: [{ datasetId: 1, column: { name: 'column3' } }],
      controlValues: { enableEmptyFilter: false },
      chartsInScope: [semantic ? 1 : 2],
      tabsInScope: [semantic ? 'TAB-active' : 'TAB-inactive'],
    });

    const stateWithTabsAndFilters = {
      ...stateWithoutNativeFilters,
      dashboardLayout: {
        present: dashboardLayoutWithTabs,
        past: [],
        future: [],
      },
      dashboardState: {
        ...stateWithoutNativeFilters.dashboardState,
        activeTabs: ['TAB-active'],
      },
      dashboardInfo: {
        id: 1,
        dash_edit_perm: true,
        metadata: {
          native_filter_configuration: [
            inScopeFilter,
            outOfScopeRequiredFilter,
            outOfScopeNonRequiredFilter,
          ],
        },
      },
      dataMask: {
        [inScopeFilterId]: createDataMask(inScopeFilterId, ['value1'], {
          filters: [{ col: 'column1', op: 'IN', val: ['value1'] }],
        }),
        [outOfScopeRequiredFilterId]: createDataMask(
          outOfScopeRequiredFilterId,
          ['value2'],
          { filters: [{ col: 'column2', op: 'IN', val: ['value2'] }] },
        ),
        [outOfScopeNonRequiredFilterId]: createDataMask(
          outOfScopeNonRequiredFilterId,
          ['value3'],
          { filters: [{ col: 'column3', op: 'IN', val: ['value3'] }] },
        ),
      },
      nativeFilters: {
        filters: {
          [inScopeFilterId]: inScopeFilter,
          [outOfScopeRequiredFilterId]: outOfScopeRequiredFilter,
          [outOfScopeNonRequiredFilterId]: outOfScopeNonRequiredFilter,
        },
        filtersState: {},
      },
    };

    const props = createOpenedBarProps();
    renderFilterBar(props, stateWithTabsAndFilters);

    await act(async () => {
      jest.advanceTimersByTime(300);
    });

    const clearButton = screen.getByTestId(getTestId('clear-button'));
    expect(clearButton).toBeInTheDocument();

    await act(async () => {
      await userEvent.click(clearButton);
    });
    expect(updateDataMaskSpy).not.toHaveBeenCalled();

    // After Apply: only the in-scope filter was cleared. Out-of-scope filters
    // retain their original values (Apply re-dispatches them unchanged).
    const applyButton = screen.getByTestId(getTestId('apply-button'));
    await act(async () => {
      await userEvent.click(applyButton);
    });

    expect(updateDataMaskSpy).toHaveBeenCalledWith(inScopeFilterId, {
      id: inScopeFilterId,
      filterState: { value: null, validateStatus: undefined },
      extraFormData: semantic
        ? {
            semantic_selection_sources: [
              { datasource: '1__semantic_view', version: null },
            ],
          }
        : {},
    });

    // Out-of-scope filters keep their existing values; not cleared
    const outOfScopeRequiredCall = updateDataMaskSpy.mock.calls.find(
      call => call[0] === outOfScopeRequiredFilterId,
    );
    expect(outOfScopeRequiredCall?.[1]?.filterState?.value).toEqual(['value2']);
    expect(outOfScopeRequiredCall?.[1]?.extraFormData).toEqual({
      filters: [{ col: 'column2', op: 'IN', val: ['value2'] }],
    });
    const outOfScopeNonRequiredCall = updateDataMaskSpy.mock.calls.find(
      call => call[0] === outOfScopeNonRequiredFilterId,
    );
    expect(outOfScopeNonRequiredCall?.[1]?.filterState?.value).toEqual(
      semantic ? null : ['value3'],
    );
    if (semantic)
      expect(outOfScopeNonRequiredCall?.[1]?.extraFormData).toEqual({});

    updateDataMaskSpy.mockRestore();
  },
);

test('Clear All on a required filter disables Apply via validateStatus', async () => {
  const filterId = 'NATIVE_FILTER-required-clear';
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const requiredFilter = createFilter({
    id: filterId,
    name: 'Required Region',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'region' } }],
    controlValues: { enableEmptyFilter: true },
    chartsInScope: [18],
  });
  const state = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [requiredFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [filterId]: createDataMask(filterId, ['East'], {
        filters: [{ col: 'region', op: 'IN', val: ['East'] }],
      }),
    },
    nativeFilters: {
      filters: { [filterId]: requiredFilter },
      filtersState: {},
    },
  };

  const props = createOpenedBarProps();
  renderFilterBar(props, state);
  await act(async () => {
    jest.advanceTimersByTime(300);
  });

  const clearBtn = screen.getByTestId(getTestId('clear-button'));
  await act(async () => {
    await userEvent.click(clearBtn);
  });

  // No dispatch yet; Apply should be disabled because the required filter is empty
  expect(updateDataMaskSpy).not.toHaveBeenCalled();
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
  updateDataMaskSpy.mockRestore();
});

test('FilterBar renders the configured filter name in the bar', async () => {
  const filterId = 'NATIVE_FILTER-name-render';
  const filter = createFilter({
    id: filterId,
    name: 'Region',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'region' } }],
    chartsInScope: [18],
  });
  const state = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [filter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: { [filterId]: createDataMask(filterId, undefined, {}) },
    nativeFilters: {
      filters: { [filterId]: filter },
      filtersState: {},
    },
  };

  const props = createOpenedBarProps();
  renderFilterBar(props, state);
  await act(async () => {
    jest.advanceTimersByTime(300);
  });

  expect(await screen.findByText('Region')).toBeInTheDocument();
});

test('Clicking the gear "Add or edit filters and controls" item opens the FiltersConfigModal', async () => {
  const props = createOpenedBarProps();
  renderFilterBar(props, stateWithoutNativeFilters);
  await act(async () => {
    jest.advanceTimersByTime(100);
  });

  const gear = await screen.findByTestId('filterbar-orientation-icon');
  await userEvent.click(gear);

  const addEditItem = await screen.findByText(
    'Add or edit filters and controls',
  );
  await userEvent.click(addEditItem);

  expect(
    await screen.findByRole('dialog', {
      name: 'Add or edit filters and controls',
    }),
  ).toBeInTheDocument();
});

test('FilterBar with orientation=Horizontal routes to Horizontal layout instead of Vertical', async () => {
  // Migrated from the disabled Cypress spec _skip.horizontalFilterBar.test.ts:
  // proves the orientation prop selects the Horizontal subtree. The settings
  // gear (FilterBarSettings) is rendered only by Horizontal.tsx — Vertical.tsx
  // does not mount it — so its presence is a horizontal-exclusive positive
  // signal that won't false-pass if vertical heading copy is tuned. We flush
  // all pending fake timers to clear useInitialization's setTimeout
  // regardless of the production timeout literal.
  const filter = createFilter({
    id: 'NATIVE_FILTER-h1',
    name: 'Horizontal filter',
  });
  const dataMask = createDataMask(filter.id);
  const state = createStateWithFilter(filter, dataMask, {
    filterBarOrientation: FilterBarOrientation.Horizontal,
  });

  render(<FilterBar orientation={FilterBarOrientation.Horizontal} />, {
    initialState: state,
    useDnd: true,
    useRedux: true,
    useRouter: true,
  });

  await act(async () => {
    jest.runAllTimers();
  });

  expect(screen.getByRole('img', { name: 'setting' })).toBeInTheDocument();
});

test('FilterBar with orientation=Horizontal and no filters shows empty state alongside default actions', async () => {
  // Covers the second half of the horizontal filter bar work ("show all default
  // actions in horizontal mode"). The original Cypress spec asserted four
  // affordances render when the bar is horizontal with no filters: the
  // empty-state copy, the settings gear, the action-buttons block, and the
  // create-filter entry inside the gear menu. The dropdown contents are
  // already covered by FilterBarSettings.test.tsx; here we keep scope to
  // the layout-level affordances that are exclusive to Horizontal.tsx.
  // Reload-persistence (the rest of #107390) is out of RTL scope and stays
  // queued for Playwright.
  const state = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      metadata: {
        native_filter_configuration: [],
        filterBarOrientation: FilterBarOrientation.Horizontal,
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    nativeFilters: { filters: {}, filtersState: {} },
  };

  render(<FilterBar orientation={FilterBarOrientation.Horizontal} />, {
    initialState: state,
    useDnd: true,
    useRedux: true,
    useRouter: true,
  });

  await act(async () => {
    jest.runAllTimers();
  });

  expect(screen.getByTestId('horizontal-filterbar-empty')).toHaveTextContent(
    'No filters are currently added to this dashboard.',
  );
  expect(screen.getByRole('img', { name: 'setting' })).toBeInTheDocument();
  expect(screen.getByTestId('filterbar-action-buttons')).toBeInTheDocument();
});

test('required filter with a default value auto-applies on load without touching other filters', async () => {
  // Regression proof for #34617: a dashboard with a required filter that has
  // a default value used to leave the default un-applied (and Apply blocked
  // by a stale validateStatus) until the user touched every filter. Since the
  // auto-apply logic introduced by #36927, FilterBar dispatches the derived
  // dataMask itself as soon as the filter control finishes loading — the user
  // never has to touch the other filters, or the filter bar at all.
  const requiredId = 'NATIVE_FILTER-required-with-default';
  const untouchedId = 'NATIVE_FILTER-untouched';
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');

  fetchMock.post(
    'glob:*/api/v1/chart/data',
    {
      result: [
        {
          data: [{ region: 'East' }, { region: 'West' }],
          colnames: ['region'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    },
    { name: 'chart-data-issue-34617' },
  );

  const requiredFilter = createFilter({
    id: requiredId,
    name: 'Required Region',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'region' } }],
    controlValues: { enableEmptyFilter: true },
    defaultDataMask: { filterState: { value: ['East'] }, extraFormData: {} },
    chartsInScope: [18],
  });
  const untouchedFilter = createFilter({
    id: untouchedId,
    name: 'Untouched Color',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'color' } }],
    chartsInScope: [18],
  });

  const state = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [requiredFilter, untouchedFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    // The default value has been hydrated into the applied dataMask, but its
    // extraFormData has not been derived yet — the state right after a
    // dashboard with default filter values loads.
    dataMask: {
      [requiredId]: createDataMask(requiredId, ['East'], {}),
    },
    nativeFilters: {
      filters: {
        [requiredId]: requiredFilter,
        [untouchedId]: untouchedFilter,
      },
      filtersState: {},
    },
  };

  const props = createOpenedBarProps();
  renderFilterBar(props, state);

  // Flush the filter control's data fetch and the plugin's initialization
  // effects (same timer pattern as the other tests in this file).
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Once the filter control loads its values and emits the dataMask derived
  // from the default value, FilterBar auto-applies it to Redux instead of
  // holding it hostage behind a disabled Apply button.
  await waitFor(() => {
    expect(updateDataMaskSpy).toHaveBeenCalledWith(
      requiredId,
      expect.objectContaining({
        extraFormData: {
          filters: [{ col: 'region', op: 'IN', val: ['East'] }],
        },
        filterState: expect.objectContaining({ value: ['East'] }),
      }),
    );
  });

  // The other filter was never touched, and no dispatch was needed for it.
  expect(updateDataMaskSpy.mock.calls.every(([id]) => id === requiredId)).toBe(
    true,
  );

  // Nothing is left pending: the default value is already applied, so the
  // Apply button is not blocking on untouched filters.
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();

  updateDataMaskSpy.mockRestore();
});

test('FilterBar POSTs a new filter state key and writes it to the URL when none exists', async () => {
  window.history.pushState(null, '', '/dashboard/1/');

  fetchMock.post(
    'glob:*/api/v1/dashboard/1/filter_state*',
    { key: 'brand-new-key' },
    { name: 'index-create-filter-key' },
  );
  // Isolate this test's assertions from any debounced publishDataMask call
  // left pending by an earlier test sharing the same module-level debounce.
  fetchMock.clearHistory();

  const filterId = 'NATIVE_FILTER-create-key-test';
  const selectFilter = createFilter({
    id: filterId,
    name: 'Region',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'region' } }],
    defaultDataMask: { filterState: { value: null }, extraFormData: {} },
    chartsInScope: [18],
  });
  const stateWithSelect = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [selectFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [filterId]: createDataMask(filterId, ['East'], {
        filters: [{ col: 'region', op: 'IN', val: ['East'] }],
      }),
    },
    nativeFilters: {
      filters: { [filterId]: selectFilter },
      filtersState: {},
    },
  };

  const props = createOpenedBarProps();
  renderFilterBar(props, stateWithSelect);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls('index-create-filter-key').length,
    ).toBeGreaterThanOrEqual(1);
  });
  const createCalls = fetchMock.callHistory.calls('index-create-filter-key');
  const createCall = createCalls[createCalls.length - 1];
  expect(createCall.options?.method).toBe('post');
  expect(JSON.parse(createCall.options?.body as string).value).toContain(
    'East',
  );

  await waitFor(() => {
    expect(window.location.search).toContain(
      'native_filters_key=brand-new-key',
    );
  });
});

test('FilterBar PUTs the filter state key already present in the URL on Apply instead of creating a new one', async () => {
  window.history.pushState(null, '', '/dashboard/1/');

  fetchMock.post(
    'glob:*/api/v1/dashboard/1/filter_state*',
    { key: 'mount-key' },
    { name: 'index-create-filter-key-2' },
  );
  fetchMock.put(
    'glob:*/api/v1/dashboard/1/filter_state/mount-key*',
    { message: 'Value updated' },
    { name: 'index-update-filter-key' },
  );
  fetchMock.clearHistory();

  const filterId = 'NATIVE_FILTER-update-key-test';
  const selectFilter = createFilter({
    id: filterId,
    name: 'Region',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'region' } }],
    defaultDataMask: { filterState: { value: null }, extraFormData: {} },
    chartsInScope: [18],
  });
  const stateWithSelect = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [selectFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [filterId]: createDataMask(filterId, ['East'], {
        filters: [{ col: 'region', op: 'IN', val: ['East'] }],
      }),
    },
    nativeFilters: {
      filters: { [filterId]: selectFilter },
      filtersState: {},
    },
  };

  const props = createOpenedBarProps();
  renderFilterBar(props, stateWithSelect);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // The initial mount always creates a fresh key (the update-vs-create branch
  // only takes the update path once an Apply has happened in this session).
  await waitFor(() => {
    expect(window.location.search).toContain('native_filters_key=mount-key');
  });
  fetchMock.clearHistory();

  const clearBtn = screen.getByTestId(getTestId('clear-button'));
  expect(clearBtn).not.toBeDisabled();
  await act(async () => {
    await userEvent.click(clearBtn);
  });
  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  expect(applyBtn).not.toBeDisabled();
  await act(async () => {
    await userEvent.click(applyBtn);
  });

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls('index-update-filter-key').length,
    ).toBeGreaterThanOrEqual(1);
  });
  expect(fetchMock.callHistory.calls('index-create-filter-key-2')).toHaveLength(
    0,
  );
  const updateCalls = fetchMock.callHistory.calls('index-update-filter-key');
  const updateCall = updateCalls[updateCalls.length - 1];
  const updatedDataMask = JSON.parse(
    JSON.parse(updateCall.options?.body as string).value,
  );
  expect(updatedDataMask[filterId].filterState.value).toBeNull();
});

test('FilterBar with orientation=Vertical renders Vertical layout (sanity counterpart to the horizontal routing test)', () => {
  // Paired control for the routing test above: with Vertical orientation,
  // the settings gear must NOT be present (Vertical.tsx does not render
  // FilterBarSettings). Confirms the routing signal is horizontal-exclusive,
  // not a coincidence of when timers fire.
  const props = createClosedBarProps();
  renderFilterBar(props);
  expect(screen.getByText('Filters and controls')).toBeInTheDocument();
  expect(
    screen.queryByRole('img', { name: 'setting' }),
  ).not.toBeInTheDocument();
});

const TIME_FILTER_ID = 'NATIVE_FILTER-time-range';

function mockTimeRangeRequests() {
  setupTimeRangeMocks();
  mockedFetchTimeRange.mockResolvedValue({
    value: '2021-04-01T00:00:00 ≤ ds < 2021-05-01T00:00:00',
    isEmpty: false,
  });
  fetchMock.removeRoute('time-filter-chart-data');
  fetchMock.post(
    'glob:*/api/v1/chart/data',
    {
      result: [
        {
          data: [{ ds: '2021-04-14T00:00:00' }],
          colnames: ['ds'],
          coltypes: [2],
          applied_filters: [],
        },
      ],
    },
    { name: 'time-filter-chart-data' },
  );
}

function renderTimeFilterBar(
  dataMask: Record<string, unknown>,
  dashboardInfoOverrides: Record<string, unknown> = {},
) {
  const filter = createFilter({
    id: TIME_FILTER_ID,
    name: 'Time range',
    filterType: 'filter_time',
    targets: [{ datasetId: 7, column: { name: 'ds' } }],
    chartsInScope: [18],
  });
  const state = {
    ...createStateWithFilter(filter, createDataMask(TIME_FILTER_ID), {
      filterBarOrientation: FilterBarOrientation.Horizontal,
      metadata: {
        native_filter_configuration: [filter],
        chart_configuration: {},
      },
      ...dashboardInfoOverrides,
    }),
    dataMask,
  };
  const store: Store = createStore(state, reducerIndex);

  render(<FilterBar orientation={FilterBarOrientation.Horizontal} />, {
    store,
    useDnd: true,
    useRouter: true,
  });

  return store;
}

const getAppliedTimeMask = (store: Store) =>
  (store.getState() as RootState).dataMask[TIME_FILTER_ID];

async function selectCurrentMonth(currentLabel: string) {
  await userEvent.click(screen.getByText(currentLabel));
  await userEvent.click(screen.getByLabelText(/^Range type/));
  await userEvent.click(screen.getByText('Current'));
  await userEvent.click(screen.getByRole('radio', { name: 'Current month' }));
  await userEvent.click(
    screen.getByTestId('date-filter-control__apply-button'),
  );
}

async function applyAndClearCurrentMonth(store: Store) {
  const applyButton = screen.getByTestId(getTestId('apply-button'));

  await selectCurrentMonth('No filter');

  // The selected range differs from the applied state, so Apply enables.
  expect(screen.getByText('Current month')).toBeInTheDocument();
  expect(applyButton).toBeEnabled();

  await userEvent.click(applyButton);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  expect(getAppliedTimeMask(store)).toEqual(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: 'Current month' }),
      extraFormData: { time_range: 'Current month' },
    }),
  );
  // The applied range stays visible in the filter bar.
  expect(screen.getByText('Current month')).toBeInTheDocument();
  expect(screen.queryByText('No filter')).not.toBeInTheDocument();
  expect(applyButton).toBeDisabled();

  // Clear All stays available and clears the applied range.
  const clearAllButton = screen.getByRole('button', { name: 'Clear all' });
  expect(clearAllButton).toBeEnabled();
  await userEvent.click(clearAllButton);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  expect(applyButton).toBeEnabled();
  await userEvent.click(applyButton);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  expect(getAppliedTimeMask(store)?.extraFormData).toEqual({});
  expect(screen.getByText('No filter')).toBeInTheDocument();
}

test('FilterBar applies a time range selected from an empty applied entry and keeps its label', async () => {
  mockTimeRangeRequests();
  const store = renderTimeFilterBar({
    [TIME_FILTER_ID]: {
      id: TIME_FILTER_ID,
      filterState: {},
      extraFormData: {},
      ownState: {},
    },
  });

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  expect(screen.getByText('No filter')).toBeInTheDocument();
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();

  await applyAndClearCurrentMonth(store);
});

test('FilterBar applies a time range selected for a filter without an applied entry', async () => {
  mockTimeRangeRequests();
  const store = renderTimeFilterBar({});

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  expect(screen.getByText('No filter')).toBeInTheDocument();

  await applyAndClearCurrentMonth(store);
});

test('FilterBar drops the selected time range when cross-filtering is disabled', async () => {
  mockTimeRangeRequests();
  // The settings toggle saves the new value through the dashboard PUT API.
  // Echo the submitted metadata so the filter configuration survives the save.
  const updateDashboardApi = jest.fn(
    async ({ json_metadata }: { json_metadata: string }) => ({
      result: { json_metadata },
      last_modified_time: 1,
    }),
  );
  mockedMakeApi.mockReturnValue(updateDashboardApi);
  const store = renderTimeFilterBar(
    {
      [TIME_FILTER_ID]: createDataMask(TIME_FILTER_ID, 'Last week', {
        time_range: 'Last week',
      }),
    },
    { crossFiltersEnabled: true },
  );

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  expect(screen.getByText('Last week')).toBeInTheDocument();

  // Turn cross-filtering off through the filter bar settings menu, the same
  // way a user does, so the production code path clears the data masks.
  await userEvent.click(screen.getByRole('button', { name: 'setting' }));
  await userEvent.click(screen.getByText('Enable cross-filtering'));
  await act(async () => {
    jest.advanceTimersByTime(300);
  });

  expect(updateDashboardApi).toHaveBeenCalledWith({
    json_metadata: expect.stringContaining('"cross_filters_enabled":false'),
  });
  expect(
    (store.getState() as RootState).dashboardInfo.crossFiltersEnabled,
  ).toBe(false);
  expect(getAppliedTimeMask(store)).toBeUndefined();
  // The time filter is still configured and rendered; only its stale
  // selection is gone.
  expect(screen.getByText('Time range')).toBeInTheDocument();
  expect(screen.getByText('No filter')).toBeInTheDocument();
  expect(screen.queryByText('Last week')).not.toBeInTheDocument();
});

test('FilterBar keeps the link key while a fallback hold is active, then writes a new key on Apply', async () => {
  fetchMock.post(
    'glob:*/api/v1/dashboard/1/filter_state*',
    { key: 'new-key' },
    { name: 'index-create-filter-key' },
  );
  fetchMock.put(
    'glob:*/api/v1/dashboard/1/filter_state/original-key*',
    { message: 'updated' },
    { name: 'index-update-filter-key' },
  );
  // Let any debounced or in-flight publish left by an earlier test finish
  // before the URL and call history are set up for this test.
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  await act(async () => {
    await Promise.resolve();
  });
  window.history.pushState(
    null,
    '',
    '/dashboard/1/?native_filters_key=original-key',
  );
  fetchMock.clearHistory();
  holdFilterKeyPublish('original-key');

  const filterId = 'NATIVE_FILTER-hold-test';
  const selectFilter = createFilter({
    id: filterId,
    name: 'Region',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'region' } }],
    defaultDataMask: { filterState: { value: null }, extraFormData: {} },
    chartsInScope: [18],
  });
  const stateWithSelect = {
    ...stateWithoutNativeFilters,
    user: { userId: 1 },
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [selectFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [filterId]: createDataMask(filterId, ['East'], {
        filters: [{ col: 'region', op: 'IN', val: ['East'] }],
      }),
    },
    nativeFilters: {
      filters: { [filterId]: selectFilter },
      filtersState: {},
    },
  };

  renderFilterBar(createOpenedBarProps(), stateWithSelect);
  await act(async () => {
    jest.advanceTimersByTime(2000);
  });

  // Held: nothing is created or updated and the URL keeps the original key.
  expect(fetchMock.callHistory.calls('index-create-filter-key')).toHaveLength(
    0,
  );
  expect(fetchMock.callHistory.calls('index-update-filter-key')).toHaveLength(
    0,
  );
  expect(window.location.search).toContain('native_filters_key=original-key');

  // The viewer changes a filter and applies it: a new key is created and the
  // original key's saved state is not overwritten.
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('clear-button')));
  });
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });
  await act(async () => {
    jest.advanceTimersByTime(2000);
  });

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls('index-create-filter-key').length,
    ).toBeGreaterThanOrEqual(1);
  });
  expect(fetchMock.callHistory.calls('index-update-filter-key')).toHaveLength(
    0,
  );
  resetFilterKeyHold();
});

test.each([
  { filterType: 'filter_select', value: ['East'], required: false },
  { filterType: 'filter_select', value: undefined, required: false },
  { filterType: 'filter_range', value: [1, 10], required: false },
  { filterType: 'filter_select', value: ['East'], required: true },
  {
    filterType: 'filter_select',
    value: ['legacy'],
    required: false,
    stale: true,
  },
  {
    filterType: 'filter_select',
    value: ['legacy'],
    required: true,
    stale: true,
    requiredFirst: true,
  },
])(
  'semantic Clear all stages a current empty mask: %j',
  async ({
    filterType,
    value,
    required,
    stale = false,
    requiredFirst = false,
  }) => {
    fetchMock.post(
      'glob:*/api/v1/chart/data',
      {
        result: [
          {
            data: [{ test_column: 'East' }, { test_column: 'West' }],
            colnames: ['test_column'],
            coltypes: [1],
          },
        ],
      },
      { name: 'semantic-clear-chart-data' },
    );
    const id = 'NATIVE_FILTER-semantic-clear';
    const sources = [
      { datasource: '7__semantic_view', version: 'member-id-v1' },
    ];
    const extraFormData = {
      semantic_selection_sources: sources,
      ...(value === undefined
        ? {}
        : { filters: [{ col: 'test_column', op: 'IN', val: value }] }),
    };
    const filter = createFilter({
      id,
      filterType,
      name: 'Semantic region',
      chartsInScope: [18],
      targets: [
        {
          datasetId: 7,
          datasourceType: DatasourceType.SemanticView,
          column: { name: 'test_column' },
          semantic_selection_version: 'member-id-v1',
        },
      ],
      controlValues: { enableEmptyFilter: required },
      defaultDataMask: { filterState: { value }, extraFormData },
      ...(requiredFirst ? { requiredFirst } : {}),
    });
    const state = createStateWithFilter(
      filter,
      createDataMask(
        id,
        value,
        stale
          ? { filters: [{ col: 'old_column', op: 'IN', val: value }] }
          : extraFormData,
      ),
      { filterBarOrientation: FilterBarOrientation.Vertical },
    );
    const siblingId = 'NATIVE_FILTER-semantic-sibling';
    const sibling = createFilter({
      ...filter,
      id: siblingId,
      name: 'Other region',
    });
    state.nativeFilters.filters[siblingId] = sibling;
    state.dashboardInfo.metadata.native_filter_configuration.push(sibling);
    state.dataMask[siblingId] = createDataMask(siblingId, ['West'], {
      semantic_selection_sources: sources,
      filters: [{ col: 'test_column', op: 'IN', val: ['West'] }],
    });
    const store: Store = createStore(state, reducerIndex);
    // createStore's object-typed reducer map loses the supplied reducer state.
    const selectedMask = () =>
      (store.getState() as unknown as Pick<RootState, 'dataMask'>).dataMask[id];
    const mount = () =>
      render(
        <FilterBar
          orientation={FilterBarOrientation.Vertical}
          verticalConfig={{
            width: 280,
            height: 400,
            offset: 0,
            ...createOpenedBarProps(),
          }}
        />,
        { store, useDnd: true, useRedux: true, useRouter: true },
      );
    const view = mount();
    await act(async () => {
      jest.advanceTimersByTime(1000);
    });
    expect(screen.queryAllByText('Reselect saved filter values')).toHaveLength(
      stale ? 1 : 0,
    );
    const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
    const beforeClear = selectedMask();
    await userEvent.click(screen.getByTestId(getTestId('clear-button')));
    expect(
      screen.queryByText('Reselect saved filter values'),
    ).not.toBeInTheDocument();
    await act(async () => {
      jest.advanceTimersByTime(1000);
    });
    expect(selectedMask()).toEqual(beforeClear);
    expect(updateDataMaskSpy).not.toHaveBeenCalled();
    const apply = screen.getByTestId(getTestId('apply-button'));
    if (required) {
      expect(apply).toBeDisabled();
    } else {
      await userEvent.click(apply);
      expect(selectedMask()).toEqual(
        expect.objectContaining({
          filterState: expect.objectContaining({
            value: filterType === 'filter_range' ? [null, null] : null,
          }),
          extraFormData: { semantic_selection_sources: sources },
        }),
      );
      view.unmount();
      mount();
      await act(async () => {
        jest.advanceTimersByTime(1000);
      });
      expect(
        screen.queryByText('Reselect saved filter values'),
      ).not.toBeInTheDocument();
      expect(selectedMask().filterState?.value).toEqual(
        filterType === 'filter_range' ? [null, null] : null,
      );
      if (filterType === 'filter_select') {
        await userEvent.click(screen.getAllByRole('combobox')[0]);
        await userEvent.click(
          await screen.findByRole('option', { name: 'East' }),
        );
        expect(
          screen.getByTestId(getTestId('apply-button')),
        ).not.toBeDisabled();
      }
    }
    updateDataMaskSpy.mockRestore();
    fetchMock.removeRoute('semantic-clear-chart-data');
  },
);

const parentId = 'NATIVE_FILTER-cascade-country';
const childId = 'NATIVE_FILTER-cascade-city';

function createCascadeState() {
  const parentFilter = createFilter({
    id: parentId,
    name: 'Country',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'country' } }],
    chartsInScope: [18],
  });
  const childFilter = createFilter({
    id: childId,
    name: 'City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    chartsInScope: [18],
  });
  return {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [parentFilter, childFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [childId]: createDataMask(childId, ['New York'], {
        filters: [{ col: 'city', op: 'IN', val: ['New York'] }],
      }),
    },
    nativeFilters: {
      filters: {
        [parentId]: parentFilter,
        [childId]: childFilter,
      },
      filtersState: {},
    },
  };
}

function setupCascadeChartData() {
  // Drop any chart/data routes registered by earlier tests in this file so
  // this suite's static response always wins for the filter queries.
  fetchMock.removeRoutes();
  fetchMock.post(
    'glob:*/api/v1/chart/data',
    {
      result: [
        {
          data: [{ country: 'USA' }, { country: 'UK' }],
          colnames: ['country'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    },
    { name: 'cascade-chart-data' },
  );
}

// Returns the parent's countries for the country query and the given cities
// for the city query, so a cascade re-scopes the child's options for real.
function setupCascadeCityData(citiesByCountry: Record<string, string[]>) {
  fetchMock.removeRoutes();
  fetchMock.post('glob:*/api/v1/chart/data', async ({ options }) => {
    const body = String(options.body);
    if (!body.includes('"city"')) {
      return {
        result: [
          {
            data: [{ country: 'USA' }, { country: 'UK' }],
            colnames: ['country'],
            coltypes: [1],
            applied_filters: [],
          },
        ],
      };
    }
    // The country filter is multi-select, so the request carries every country
    // picked so far; the latest pick is the one whose cities are wanted.
    const selectedCountries: string[] = (
      JSON.parse(body).form_data?.extra_form_data?.filters ?? []
    ).flatMap((clause: { col: string; val: string[] }) =>
      clause.col === 'country' ? clause.val : [],
    );
    const country = selectedCountries[selectedCountries.length - 1] ?? 'USA';
    return {
      result: [
        {
          data: (citiesByCountry[country] ?? []).map(city => ({ city })),
          colnames: ['city'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    };
  });
}

// A required child whose values depend on `parentId`, defaulting to `city`.
function createCascadeDefaultState(childDefault: string) {
  const defaultChildId = 'NATIVE_FILTER-cascade-default-city';
  const defaultChild = createFilter({
    id: defaultChildId,
    name: 'City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    controlValues: { enableEmptyFilter: true },
    defaultDataMask: {
      filterState: { value: [childDefault] },
      extraFormData: {
        filters: [{ col: 'city', op: 'IN', val: [childDefault] }],
      },
    },
    chartsInScope: [18],
  });
  const baseState = createCascadeState();
  return {
    defaultChildId,
    state: {
      ...baseState,
      nativeFilters: {
        filters: {
          [parentId]: baseState.nativeFilters.filters[parentId],
          [defaultChildId]: defaultChild,
        },
        filtersState: {},
      },
      dashboardInfo: {
        ...baseState.dashboardInfo,
        metadata: {
          native_filter_configuration: [
            baseState.dashboardInfo.metadata.native_filter_configuration[0],
            defaultChild,
          ],
          chart_configuration: {},
        },
      },
      dataMask: {
        [parentId]: createDataMask(parentId, ['USA'], {
          filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
        }),
        [defaultChildId]: createDataMask(defaultChildId, [childDefault], {
          filters: [{ col: 'city', op: 'IN', val: [childDefault] }],
        }),
      },
    },
  };
}

async function changeCountryToUk() {
  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
  const parentSelect = within(parentFormItem).getByRole('combobox');
  await act(async () => {
    await userEvent.click(parentSelect);
  });
  const ukOption = await screen.findByText('UK');
  await act(async () => {
    await userEvent.click(ukOption);
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
}

test('a required filter set to NULL keeps Apply usable when another filter changes', async () => {
  // <NULL> is one of the options a select offers, so a required filter set to
  // it is satisfied: changing a different filter must still be applicable.
  const nullFilterId = 'NATIVE_FILTER-null-required';
  const nullFilter = createFilter({
    id: nullFilterId,
    name: 'Channel',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'channel' } }],
    controlValues: { enableEmptyFilter: true },
    chartsInScope: [18],
  });
  const otherFilter = createFilter({
    id: 'NATIVE_FILTER-other',
    name: 'Country',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'country' } }],
    chartsInScope: [18],
  });

  setupCascadeChartData();
  const state = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [otherFilter, nullFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [otherFilter.id]: createDataMask(otherFilter.id, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      // The user picked <NULL> in the required filter.
      [nullFilterId]: createDataMask(nullFilterId, [null], {
        filters: [{ col: 'channel', op: 'IN', val: [null] }],
      }),
    },
    nativeFilters: {
      filters: { [otherFilter.id]: otherFilter, [nullFilterId]: nullFilter },
      filtersState: {},
    },
  };

  renderFilterBar(createOpenedBarProps(), state);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Change the other filter: USA -> UK.
  const countryLabel = await screen.findByText('Country');
  const countryFormItem = countryLabel.closest('.ant-form-item') as HTMLElement;
  await act(async () => {
    await userEvent.click(within(countryFormItem).getByRole('combobox'));
  });
  await act(async () => {
    await userEvent.click(await screen.findByText('UK'));
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Apply stays usable, and nothing claims the NULL filter needs a value.
  await waitFor(() => {
    expect(screen.getByTestId(getTestId('apply-button'))).not.toBeDisabled();
  });
  expect(
    screen.queryByText(/needs a value before the changes can be applied/),
  ).not.toBeInTheDocument();
});

test('changing a parent filter value clears the child selection', async () => {
  setupCascadeChartData();
  // Spy must be created inside the test: earlier tests in this file restore
  // a shared spy on the same action, which would silently detach this one.
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');

  const state = createCascadeState();
  const props = createOpenedBarProps();
  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Locate the parent (Country) select control via its labeled form item,
  // then change its value from USA to UK.
  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
  const parentSelect = within(parentFormItem).getByRole('combobox');
  await act(async () => {
    await userEvent.click(parentSelect);
  });
  const ukOption = await screen.findByText('UK');
  await act(async () => {
    await userEvent.click(ukOption);
  });

  // Let the parent change propagate through the filter tree.
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Apply the staged changes. The child (City) must be dispatched with a
  // cleared value — New York is not a valid city under UK.
  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  await act(async () => {
    await userEvent.click(applyBtn);
  });

  const childCall = updateDataMaskSpy.mock.calls.find(
    call => call[0] === childId,
  );
  expect(childCall).toBeDefined();
  expect(childCall![1]?.filterState?.value).toEqual(null);
  expect(childCall![1]?.extraFormData).toEqual({});
});

test('changing a parent filter value re-seeds a defaultToFirstItem child', async () => {
  setupCascadeCityData({ USA: ['Champaign'], UK: ['London', 'Manchester'] });
  const defaultFirstChildId = 'NATIVE_FILTER-cascade-default-first';
  const defaultFirstChild = createFilter({
    id: defaultFirstChildId,
    name: 'Default City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    controlValues: { defaultToFirstItem: true },
    chartsInScope: [18],
  });
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');

  const state = {
    ...createCascadeState(),
    nativeFilters: {
      filters: {
        [parentId]: createCascadeState().nativeFilters.filters[parentId],
        [defaultFirstChildId]: defaultFirstChild,
      },
      filtersState: {},
    },
    dashboardInfo: {
      ...createCascadeState().dashboardInfo,
      metadata: {
        native_filter_configuration: [
          createCascadeState().dashboardInfo.metadata
            .native_filter_configuration[0],
          defaultFirstChild,
        ],
        chart_configuration: {},
      },
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [defaultFirstChildId]: createDataMask(
        defaultFirstChildId,
        ['Champaign'],
        { filters: [{ col: 'city', op: 'IN', val: ['Champaign'] }] },
      ),
    },
  };
  const props = createOpenedBarProps();
  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
  const parentSelect = within(parentFormItem).getByRole('combobox');
  await act(async () => {
    await userEvent.click(parentSelect);
  });
  const ukOption = await screen.findByText('UK');
  await act(async () => {
    await userEvent.click(ukOption);
  });

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  await act(async () => {
    await userEvent.click(applyBtn);
  });

  // The child re-initializes against the options the new parent value scopes,
  // so Apply commits the first of those rather than a pending empty value.
  const childCall = updateDataMaskSpy.mock.calls
    .filter(call => call[0] === defaultFirstChildId)
    .at(-1);
  expect(childCall).toBeDefined();
  expect(childCall![1]?.filterState?.value).toEqual(['London']);
  expect(childCall![1]?.extraFormData?.filters).toEqual([
    { col: 'city', op: 'IN', val: ['London'] },
  ]);
});

test('a defaultToFirstItem child applied before its options load commits the first option once they arrive', async () => {
  setupCascadeChartData();
  const defaultFirstChildId = 'NATIVE_FILTER-cascade-default-first';
  const defaultFirstChild = createFilter({
    id: defaultFirstChildId,
    name: 'Default City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    controlValues: { defaultToFirstItem: true },
    chartsInScope: [18],
  });

  // City options for the UK are held back until released, so Apply can be
  // clicked while the child is still resolving its new first option.
  let releaseUkCities: () => void = () => {};
  const ukCities = new Promise<void>(resolve => {
    releaseUkCities = resolve;
  });
  const cityResponse = (city: string) => ({
    result: [
      {
        data: [{ city }],
        colnames: ['city'],
        coltypes: [1],
        applied_filters: [],
      },
    ],
  });
  fetchMock.removeRoutes();
  fetchMock.post('glob:*/api/v1/chart/data', async ({ options }) => {
    const body = String(options.body);
    if (!body.includes('"city"')) {
      return {
        result: [
          {
            data: [{ country: 'USA' }, { country: 'UK' }],
            colnames: ['country'],
            coltypes: [1],
            applied_filters: [],
          },
        ],
      };
    }
    if (body.includes('"UK"')) {
      await ukCities;
      return cityResponse('London');
    }
    return cityResponse('Champaign');
  });

  const baseState = createCascadeState();
  const state = {
    ...baseState,
    nativeFilters: {
      filters: {
        [parentId]: baseState.nativeFilters.filters[parentId],
        [defaultFirstChildId]: defaultFirstChild,
      },
      filtersState: {},
    },
    dashboardInfo: {
      ...baseState.dashboardInfo,
      metadata: {
        native_filter_configuration: [
          baseState.dashboardInfo.metadata.native_filter_configuration[0],
          defaultFirstChild,
        ],
        chart_configuration: {},
      },
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [defaultFirstChildId]: createDataMask(
        defaultFirstChildId,
        ['Champaign'],
        { filters: [{ col: 'city', op: 'IN', val: ['Champaign'] }] },
      ),
    },
  };
  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
  const parentSelect = within(parentFormItem).getByRole('combobox');
  await act(async () => {
    await userEvent.click(parentSelect);
  });
  const ukOption = await screen.findByText('UK');
  await act(async () => {
    await userEvent.click(ukOption);
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Apply while the UK city options are still loading: the child commits
  // its cleared value, dropping the stale Champaign clause.
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });
  expect(
    (store.getState() as RootState).dataMask[defaultFirstChildId]?.filterState
      ?.value,
  ).toBeUndefined();

  // Once the options arrive, the first one is applied without a second
  // Apply, so the charts use the selection the control shows.
  await act(async () => {
    releaseUkCities();
    jest.advanceTimersByTime(1000);
  });
  await waitFor(() => {
    expect(
      (store.getState() as RootState).dataMask[defaultFirstChildId]?.filterState
        ?.value,
    ).toEqual(['London']);
  });
  expect(
    (store.getState() as RootState).dataMask[defaultFirstChildId]?.extraFormData
      ?.filters,
  ).toEqual([{ col: 'city', op: 'IN', val: ['London'] }]);
});

test('a parent change returns a dependent child to its default when the default is still an option', async () => {
  setupCascadeCityData({
    USA: ['New York', 'London'],
    UK: ['London', 'Manchester'],
  });
  const { defaultChildId, state } = createCascadeDefaultState('London');
  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  await changeCountryToUk();

  // The child's default is a valid UK city, so it goes back to the default
  // rather than being left empty, and Apply stays usable.
  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  await waitFor(() => {
    expect(applyBtn).not.toBeDisabled();
  });
  await act(async () => {
    await userEvent.click(applyBtn);
  });
  await waitFor(() => {
    expect(
      (store.getState() as RootState).dataMask[defaultChildId]?.filterState
        ?.value,
    ).toEqual(['London']);
  });
  expect(
    (store.getState() as RootState).dataMask[defaultChildId]?.extraFormData
      ?.filters,
  ).toEqual([{ col: 'city', op: 'IN', val: ['London'] }]);
});

test('a parent change leaves a dependent child empty when its default is no longer an option, and says which filter is blocking Apply', async () => {
  setupCascadeCityData({ USA: ['New York'], UK: ['London'] });
  const { state } = createCascadeDefaultState('New York');
  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  await changeCountryToUk();

  // New York is not a UK city, so the child settles on an explicit empty
  // value rather than a selection the new parent value excludes.
  await waitFor(() => {
    expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
  });

  // The required child is what holds Apply back, so Apply says so by name —
  // it may be the only sign, since the child can sit under "More filters".
  const wrapper = screen.getByTestId(getTestId('apply-button'))
    .parentElement as HTMLElement;
  await act(async () => {
    await userEvent.hover(wrapper);
  });
  expect(
    await screen.findByText(
      'This filter needs a value before the changes can be applied: City',
    ),
  ).toBeInTheDocument();

  // And the control shows no selection, rather than a default the new parent
  // value excludes.
  const cityFormItem = screen
    .getByText('City')
    .closest('.ant-form-item') as HTMLElement;
  expect(within(cityFormItem).queryByTitle('New York')).not.toBeInTheDocument();
});

test.each([
  {
    name: 'returns a dependent Range child to its default when the re-scoped domain still admits it',
    domain: { min: 0, max: 100 },
    expected: [20, 60],
  },
  {
    name: 'settles a dependent Range child empty when the re-scoped domain excludes its default',
    domain: { min: 0, max: 10 },
    expected: [null, null],
  },
  {
    // Null aggregates: the parent's new value scopes no rows at all, so there
    // is no domain to judge the default against and it must not come back.
    name: 'settles a dependent Range child empty when the re-scoped domain is empty',
    domain: { min: null, max: null },
    expected: [null, null],
  },
])('changing a parent filter value $name', async ({ domain, expected }) => {
  // The same rule as a Select child, for the other filter type that can depend
  // on another: resolve the configured default against the newly scoped data.
  const rangeChildId = 'NATIVE_FILTER-cascade-default-age';
  const rangeChildFilter = createFilter({
    id: rangeChildId,
    name: 'Age',
    filterType: 'filter_range',
    targets: [{ datasetId: 7, column: { name: 'age' } }],
    cascadeParentIds: [parentId],
    defaultDataMask: {
      filterState: { value: [20, 60] },
      extraFormData: {
        filters: [
          { col: 'age', op: '>=', val: 20 },
          { col: 'age', op: '<=', val: 60 },
        ],
      },
    },
    chartsInScope: [18],
  });
  const parentFilter = createFilter({
    id: parentId,
    name: 'Country',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'country' } }],
    chartsInScope: [18],
  });
  const state = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [parentFilter, rangeChildFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [rangeChildId]: createDataMask(rangeChildId, [20, 60], {
        filters: [
          { col: 'age', op: '>=', val: 20 },
          { col: 'age', op: '<=', val: 60 },
        ],
      }),
    },
    nativeFilters: {
      filters: { [parentId]: parentFilter, [rangeChildId]: rangeChildFilter },
      filtersState: {},
    },
  };

  // The age domain narrows once the parent's new value scopes it.
  fetchMock.removeRoutes();
  fetchMock.post('glob:*/api/v1/chart/data', async ({ options }) => {
    const body = String(options.body);
    if (!body.includes('"age"')) {
      return {
        result: [
          {
            data: [{ country: 'USA' }, { country: 'UK' }],
            colnames: ['country'],
            coltypes: [1],
            applied_filters: [],
          },
        ],
      };
    }
    return {
      result: [
        {
          data: [body.includes('"UK"') ? domain : { min: 0, max: 100 }],
          colnames: ['min', 'max'],
          coltypes: [0, 0],
          applied_filters: [],
        },
      ],
    };
  });

  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  await changeCountryToUk();

  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });

  await waitFor(() => {
    expect(
      (store.getState() as RootState).dataMask[rangeChildId]?.filterState
        ?.value,
    ).toEqual(expected);
  });
});

test('a value picked on a mid-chain filter while its options reload still clears its own descendants', async () => {
  // Country -> City -> District. The control stays usable while its options
  // reload, so a pick made then is the user's, not the cascade resolving a
  // default -- and District must be re-scoped against it rather than keeping a
  // selection the pick may exclude.
  const cityId = 'NATIVE_FILTER-cascade-pick-city';
  const districtId = 'NATIVE_FILTER-cascade-pick-district';
  const cityFilter = createFilter({
    id: cityId,
    name: 'City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    defaultDataMask: {
      filterState: { value: ['London'] },
      extraFormData: { filters: [{ col: 'city', op: 'IN', val: ['London'] }] },
    },
    chartsInScope: [18],
  });
  const districtFilter = createFilter({
    id: districtId,
    name: 'District',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'district' } }],
    cascadeParentIds: [cityId],
    defaultDataMask: {
      filterState: { value: ['Queens'] },
      extraFormData: {
        filters: [{ col: 'district', op: 'IN', val: ['Queens'] }],
      },
    },
    chartsInScope: [18],
  });
  const parentFilter = createCascadeState().nativeFilters.filters[parentId];

  // The UK city options are held back, so City is still reloading when the
  // user picks from the options it already has.
  let releaseUkCities: () => void = () => {};
  const ukCities = new Promise<void>(resolve => {
    releaseUkCities = resolve;
  });
  fetchMock.removeRoutes();
  fetchMock.post('glob:*/api/v1/chart/data', async ({ options }) => {
    const body = String(options.body);
    const column = body.includes('"district"')
      ? 'district'
      : body.includes('"city"')
        ? 'city'
        : 'country';
    if (column === 'country') {
      return {
        result: [
          {
            data: [{ country: 'USA' }, { country: 'UK' }],
            colnames: ['country'],
            coltypes: [1],
            applied_filters: [],
          },
        ],
      };
    }
    if (column === 'city') {
      if (body.includes('"UK"')) {
        await ukCities;
      }
      return {
        result: [
          {
            data: [{ city: 'New York' }, { city: 'Chicago' }],
            colnames: ['city'],
            coltypes: [1],
            applied_filters: [],
          },
        ],
      };
    }
    // Chicago has no Queens, so District's default cannot survive the pick.
    return {
      result: [
        {
          data: [
            body.includes('"Chicago"')
              ? { district: 'Loop' }
              : { district: 'Queens' },
          ],
          colnames: ['district'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    };
  });

  const state = {
    ...createCascadeState(),
    nativeFilters: {
      filters: {
        [parentId]: parentFilter,
        [cityId]: cityFilter,
        [districtId]: districtFilter,
      },
      filtersState: {},
    },
    dashboardInfo: {
      ...createCascadeState().dashboardInfo,
      metadata: {
        native_filter_configuration: [parentFilter, cityFilter, districtFilter],
        chart_configuration: {},
      },
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [cityId]: createDataMask(cityId, ['New York'], {
        filters: [{ col: 'city', op: 'IN', val: ['New York'] }],
      }),
      [districtId]: createDataMask(districtId, ['Queens'], {
        filters: [{ col: 'district', op: 'IN', val: ['Queens'] }],
      }),
    },
  };

  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  await changeCountryToUk();

  // City is mid-reload; pick from the options it still shows.
  const cityFormItem = screen
    .getByText('City')
    .closest('.ant-form-item') as HTMLElement;
  const citySelect = within(cityFormItem).getByRole('combobox');
  await act(async () => {
    await userEvent.click(citySelect);
  });
  await act(async () => {
    await userEvent.click(await screen.findByTitle('Chicago'));
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });

  // District re-scoped against the pick and found its default gone, instead of
  // keeping the one it resolved while City was still empty.
  await waitFor(() => {
    expect(
      (store.getState() as RootState).dataMask[districtId]?.filterState?.value,
    ).toBeNull();
  });

  await act(async () => {
    releaseUkCities();
    jest.advanceTimersByTime(1000);
  });
});

test('one parent change resolves a whole chain of dependent filters', async () => {
  // Country -> City -> District. City has a default and resolves it against
  // the newly scoped options; District has none and ends cleared, through its
  // grandparent rather than its own parent's change.
  setupCascadeCityData({ USA: ['New York'], UK: ['London'] });
  const cityId = 'NATIVE_FILTER-cascade-chain-city';
  const districtId = 'NATIVE_FILTER-cascade-chain-district';
  const cityFilter = createFilter({
    id: cityId,
    name: 'City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    defaultDataMask: {
      filterState: { value: ['London'] },
      extraFormData: { filters: [{ col: 'city', op: 'IN', val: ['London'] }] },
    },
    chartsInScope: [18],
  });
  const districtFilter = createFilter({
    id: districtId,
    name: 'District',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'district' } }],
    cascadeParentIds: [cityId],
    chartsInScope: [18],
  });
  const parentFilter = createCascadeState().nativeFilters.filters[parentId];
  const state = {
    ...createCascadeState(),
    nativeFilters: {
      filters: {
        [parentId]: parentFilter,
        [cityId]: cityFilter,
        [districtId]: districtFilter,
      },
      filtersState: {},
    },
    dashboardInfo: {
      ...createCascadeState().dashboardInfo,
      metadata: {
        native_filter_configuration: [parentFilter, cityFilter, districtFilter],
        chart_configuration: {},
      },
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [cityId]: createDataMask(cityId, ['New York'], {
        filters: [{ col: 'city', op: 'IN', val: ['New York'] }],
      }),
      [districtId]: createDataMask(districtId, ['Queens'], {
        filters: [{ col: 'district', op: 'IN', val: ['Queens'] }],
      }),
    },
  };

  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  await changeCountryToUk();

  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });

  await waitFor(() => {
    expect(
      (store.getState() as RootState).dataMask[cityId]?.filterState?.value,
    ).toEqual(['London']);
  });
  expect(
    (store.getState() as RootState).dataMask[districtId]?.filterState?.value,
  ).toBeNull();
  expect(
    (store.getState() as RootState).dataMask[districtId]?.extraFormData,
  ).toEqual({});
});

test('changing a parent filter value leaves a dependent Time child alone', async () => {
  // Nothing a parent selects scopes a time range, so there is no reason to
  // discard the one the user picked.
  setupCascadeCityData({ USA: ['New York'], UK: ['London'] });
  const timeChildId = 'NATIVE_FILTER-cascade-time';
  const timeChildFilter = createFilter({
    id: timeChildId,
    name: 'Period',
    filterType: 'filter_time',
    targets: [{ datasetId: 7, column: { name: 'ds' } }],
    cascadeParentIds: [parentId],
    chartsInScope: [18],
  });
  const parentFilter = createCascadeState().nativeFilters.filters[parentId];
  const state = {
    ...createCascadeState(),
    nativeFilters: {
      filters: { [parentId]: parentFilter, [timeChildId]: timeChildFilter },
      filtersState: {},
    },
    dashboardInfo: {
      ...createCascadeState().dashboardInfo,
      metadata: {
        native_filter_configuration: [parentFilter, timeChildFilter],
        chart_configuration: {},
      },
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [timeChildId]: createDataMask(timeChildId, 'Last month', {
        time_range: 'Last month',
      }),
    },
  };

  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  await changeCountryToUk();

  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });

  expect(
    (store.getState() as RootState).dataMask[timeChildId]?.filterState?.value,
  ).toEqual('Last month');
  expect(
    (store.getState() as RootState).dataMask[timeChildId]?.extraFormData,
  ).toEqual({ time_range: 'Last month' });
});

test('changing a parent filter value clears a dependent Range child with [null, null]', async () => {
  setupCascadeChartData();
  const rangeChildId = 'NATIVE_FILTER-cascade-age';
  const rangeChildFilter = createFilter({
    id: rangeChildId,
    name: 'Age',
    filterType: 'filter_range',
    targets: [{ datasetId: 7, column: { name: 'age' } }],
    cascadeParentIds: [parentId],
    chartsInScope: [18],
  });
  const state = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [
          createFilter({
            id: parentId,
            name: 'Country',
            filterType: 'filter_select',
            targets: [{ datasetId: 7, column: { name: 'country' } }],
            chartsInScope: [18],
          }),
          rangeChildFilter,
        ],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [rangeChildId]: createDataMask(rangeChildId, [10, 70], {
        filters: [
          { col: 'age', op: '>=', val: 10 },
          { col: 'age', op: '<=', val: 70 },
        ],
      }),
    },
    nativeFilters: {
      filters: {
        [parentId]: createFilter({
          id: parentId,
          name: 'Country',
          filterType: 'filter_select',
          targets: [{ datasetId: 7, column: { name: 'country' } }],
          chartsInScope: [18],
        }),
        [rangeChildId]: rangeChildFilter,
      },
      filtersState: {},
    },
  };

  // First call returns parent options; second call returns range data
  // for the child (loaded after the parent dependency resolves).
  fetchMock.removeRoutes();
  fetchMock.post(
    'glob:*/api/v1/chart/data',
    {
      result: [
        {
          data: [{ country: 'USA' }, { country: 'UK' }],
          colnames: ['country'],
          coltypes: [1],
          applied_filters: [],
        },
        {
          data: [{ min: 0, max: 100 }],
          colnames: ['min', 'max'],
          coltypes: [0, 0],
          applied_filters: [],
        },
      ],
    },
    { name: 'cascade-range-chart-data' },
  );

  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const props = createOpenedBarProps();
  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
  const parentSelect = within(parentFormItem).getByRole('combobox');
  await act(async () => {
    await userEvent.click(parentSelect);
  });
  const ukOption = await screen.findByText('UK');
  await act(async () => {
    await userEvent.click(ukOption);
  });

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  await act(async () => {
    await userEvent.click(applyBtn);
  });

  // The Range child must be cleared with [null, null], not bare null.
  // Bare null is ignored by RangeFilterPlugin's sync effect and would
  // leave stale UI (the original reviewer concern).
  const rangeChildCall = updateDataMaskSpy.mock.calls.find(
    call => call[0] === rangeChildId,
  );
  expect(rangeChildCall).toBeDefined();
  expect(rangeChildCall![1]?.filterState?.value).toEqual([null, null]);
  expect(rangeChildCall![1]?.extraFormData).toEqual({});
});

test('an optional parent first real selection clears the child', async () => {
  setupCascadeChartData();
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');

  const state = createCascadeState();
  // The parent starts with no value (no default, nothing persisted) while
  // the child still holds a persisted value from a prior combination.
  state.dataMask[parentId] = createDataMask(parentId, undefined, {});
  const props = createOpenedBarProps();
  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Locate the parent (Country) select control via its labeled form item,
  // then pick the parent's first value.
  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
  const parentSelect = within(parentFormItem).getByRole('combobox');
  await act(async () => {
    await userEvent.click(parentSelect);
  });
  const ukOption = await screen.findByText('UK');
  await act(async () => {
    await userEvent.click(ukOption);
  });

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // The first user-selected parent value is a dependency change, so the
  // child's stale persisted selection must be cleared.
  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  await act(async () => {
    await userEvent.click(applyBtn);
  });

  const childCall = updateDataMaskSpy.mock.calls.find(
    call => call[0] === childId,
  );
  expect(childCall).toBeDefined();
  expect(childCall![1]?.filterState?.value).toEqual(null);
  expect(childCall![1]?.extraFormData).toEqual({});

  updateDataMaskSpy.mockRestore();
});

test('defaultToFirstItem auto-seed does not clear the child', async () => {
  setupCascadeChartData();
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');

  const state = createCascadeState();
  // The parent auto-selects its first option on load; that initialization
  // must not be treated as a dependency change.
  state.dataMask[parentId] = createDataMask(parentId, undefined, {});
  state.nativeFilters.filters[parentId] = createFilter({
    id: parentId,
    name: 'Country',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'country' } }],
    controlValues: { defaultToFirstItem: true },
    chartsInScope: [18],
  });
  state.dashboardInfo.metadata.native_filter_configuration = [
    state.nativeFilters.filters[parentId],
    state.nativeFilters.filters[childId],
  ];
  const props = createOpenedBarProps();
  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // The child keeps its persisted value once the parent auto-seeds.
  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  await act(async () => {
    await userEvent.click(applyBtn);
  });

  const childCall = updateDataMaskSpy.mock.calls.find(
    call => call[0] === childId,
  );
  expect(childCall).toBeDefined();
  expect(childCall![1]?.filterState?.value).toEqual(['New York']);

  updateDataMaskSpy.mockRestore();
});

test('inverse-selection toggle clears the child even though the selected value is unchanged', async () => {
  setupCascadeChartData();
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');

  const state = createCascadeState();
  // Configure the parent as an inverse-selection filter so the IN / NOT IN
  // (exclude) control is available.
  const inverseParentFilter = createFilter({
    id: parentId,
    name: 'Country',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'country' } }],
    controlValues: { inverseSelection: true },
    chartsInScope: [18],
  });
  state.nativeFilters.filters[parentId] = inverseParentFilter;
  state.dashboardInfo.metadata.native_filter_configuration = [
    inverseParentFilter,
    state.nativeFilters.filters[childId],
  ];
  const props = createOpenedBarProps();
  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;

  // Flip the clause from the persisted IN ('is') to NOT IN ('is not') while
  // the selected value stays ['USA']. The plugin defaults an inverse-selection
  // filter to 'is not' on mount, so the *other* option is the real change.
  const excludeSelect = parentFormItem.querySelector(
    '.exclude-select',
  ) as HTMLElement;
  fireEvent.mouseDown(
    excludeSelect.querySelector('.ant-select-content') as HTMLElement,
  );
  const isOption = await screen.findByRole('option', { name: 'is' });
  await act(async () => {
    await userEvent.click(isOption);
  });

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // NOT IN -> IN changes the dependency clause, so the child must clear.
  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  await act(async () => {
    await userEvent.click(applyBtn);
  });

  const childCall = updateDataMaskSpy.mock.calls.find(
    call => call[0] === childId,
  );
  expect(childCall).toBeDefined();
  expect(childCall![1]?.filterState?.value).toEqual(null);
  expect(childCall![1]?.extraFormData).toEqual({});

  updateDataMaskSpy.mockRestore();
});

test('cascading clear of a required Range child keeps Apply disabled', async () => {
  setupCascadeChartData();
  const requiredRangeChildId = 'NATIVE_FILTER-cascade-required-age';
  const requiredRangeChildFilter = createFilter({
    id: requiredRangeChildId,
    name: 'Age',
    filterType: 'filter_range',
    targets: [{ datasetId: 7, column: { name: 'age' } }],
    controlValues: { enableEmptyFilter: true },
    cascadeParentIds: [parentId],
    chartsInScope: [18],
  });
  const countryFilter = createFilter({
    id: parentId,
    name: 'Country',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'country' } }],
    chartsInScope: [18],
  });
  const state = {
    ...stateWithoutNativeFilters,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: true,
      filterBarOrientation: FilterBarOrientation.Vertical,
      metadata: {
        native_filter_configuration: [countryFilter, requiredRangeChildFilter],
        chart_configuration: {},
      },
    },
    dashboardState: {
      ...stateWithoutNativeFilters.dashboardState,
      activeTabs: ['ROOT_ID'],
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [requiredRangeChildId]: createDataMask(requiredRangeChildId, [10, 70], {
        filters: [
          { col: 'age', op: '>=', val: 10 },
          { col: 'age', op: '<=', val: 70 },
        ],
      }),
    },
    nativeFilters: {
      filters: {
        [parentId]: countryFilter,
        [requiredRangeChildId]: requiredRangeChildFilter,
      },
      filtersState: {},
    },
  };

  fetchMock.removeRoutes();
  // The Range child requests MIN/MAX aggregates, which lets us tell its
  // query apart from the parent select's options query and give it numeric data.
  fetchMock.post(
    request => {
      const [url, opts] = (
        request as unknown as { args: [string, { body?: string }] }
      ).args;
      return (
        url.includes('/api/v1/chart/data') &&
        typeof opts.body === 'string' &&
        opts.body.includes('"aggregate":"MIN"')
      );
    },
    {
      result: [
        {
          data: [{ min: 0, max: 100 }],
          colnames: ['min', 'max'],
          coltypes: [0, 0],
          applied_filters: [],
        },
      ],
    },
    { name: 'cascade-required-range-minmax' },
  );
  fetchMock.post(
    // Fallback: serve the parent select's country options
    'glob:*/api/v1/chart/data',
    {
      result: [
        {
          data: [{ country: 'USA' }, { country: 'UK' }],
          colnames: ['country'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    },
    { name: 'cascade-required-range-values' },
  );

  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const props = createOpenedBarProps();
  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
  const parentSelect = within(parentFormItem).getByRole('combobox');
  await act(async () => {
    await userEvent.click(parentSelect);
  });
  const ukOption = await screen.findByText('UK');
  await act(async () => {
    await userEvent.click(ukOption);
  });

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // The required Range child must not be applied empty: Apply stays
  // disabled and the stale [10, 70] value is never re-dispatched.
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
  expect(
    updateDataMaskSpy.mock.calls.find(call => call[0] === requiredRangeChildId),
  ).toBeUndefined();

  const inputs = screen.getAllByRole('spinbutton');
  expect(inputs[0]).toHaveValue('');
  expect(inputs[1]).toHaveValue('');

  updateDataMaskSpy.mockRestore();
});

test('cascading clear applies the cleared mask to an out-of-scope required descendant without blocking Apply', async () => {
  setupCascadeChartData();
  const outOfScopeChildId = 'NATIVE_FILTER-cascade-neighborhood';
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');

  const dashboardLayoutWithTabs = {
    ROOT_ID: { id: 'ROOT_ID', type: 'ROOT', children: ['TABS-1'] },
    'TABS-1': {
      id: 'TABS-1',
      type: 'TABS',
      children: ['TAB-active', 'TAB-inactive'],
    },
    'TAB-active': {
      id: 'TAB-active',
      type: 'TAB',
      children: ['CHART_ROW-1'],
      meta: { text: 'Active Tab' },
      parents: ['ROOT_ID', 'TABS-1'],
    },
    'TAB-inactive': {
      id: 'TAB-inactive',
      type: 'TAB',
      children: ['CHART_ROW-2'],
      meta: { text: 'Inactive Tab' },
      parents: ['ROOT_ID', 'TABS-1'],
    },
    'CHART_ROW-1': {
      id: 'CHART_ROW-1',
      type: 'CHART',
      meta: { chartId: 18 },
      parents: ['ROOT_ID', 'TABS-1', 'TAB-active'],
    },
    'CHART_ROW-2': {
      id: 'CHART_ROW-2',
      type: 'CHART',
      meta: { chartId: 19 },
      parents: ['ROOT_ID', 'TABS-1', 'TAB-inactive'],
    },
  };

  // Transitive descendant of the parent, scoped to the *inactive* tab, so it
  // is out of scope while TAB-active is active. Required so the pre-fix
  // behavior (staged validateStatus 'error') also disabled Apply.
  const outOfScopeChildFilter = createFilter({
    id: outOfScopeChildId,
    name: 'Neighborhood',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'neighborhood' } }],
    cascadeParentIds: [parentId],
    controlValues: { enableEmptyFilter: true },
    chartsInScope: [19],
  });

  const state = createCascadeState();
  state.dashboardLayout = {
    present: dashboardLayoutWithTabs,
    past: [],
    future: [],
  } as unknown as typeof state.dashboardLayout;
  state.dashboardState = {
    ...state.dashboardState,
    activeTabs: ['TAB-active'],
  };
  state.nativeFilters = {
    ...state.nativeFilters,
    filters: {
      ...state.nativeFilters.filters,
      [outOfScopeChildId]: outOfScopeChildFilter,
    } as typeof state.nativeFilters.filters,
  };
  state.dashboardInfo = {
    ...state.dashboardInfo,
    metadata: {
      ...state.dashboardInfo.metadata,
      native_filter_configuration: [
        ...state.dashboardInfo.metadata.native_filter_configuration,
        outOfScopeChildFilter,
      ],
    },
  };
  state.dataMask = {
    ...state.dataMask,
    [outOfScopeChildId]: createDataMask(outOfScopeChildId, ['Texas'], {
      filters: [{ col: 'neighborhood', op: 'IN', val: ['Texas'] }],
    }),
  } as typeof state.dataMask;

  const props = createOpenedBarProps();
  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Change the in-scope parent from USA to UK.
  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
  const parentSelect = within(parentFormItem).getByRole('combobox');
  await act(async () => {
    await userEvent.click(parentSelect);
  });
  const ukOption = await screen.findByText('UK');
  await act(async () => {
    await userEvent.click(ukOption);
  });

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Apply must stay enabled: the out-of-scope required descendant is
  // cleared without a staged validateStatus 'error', which would otherwise
  // disable Apply from a tab where that filter cannot even be edited.
  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  expect(applyBtn).not.toBeDisabled();

  await act(async () => {
    await userEvent.click(applyBtn);
  });

  // The in-scope child is cascade-cleared.
  const childCall = updateDataMaskSpy.mock.calls.find(
    call => call[0] === childId,
  );
  expect(childCall).toBeDefined();
  expect(childCall![1]?.filterState?.value).toEqual(null);
  expect(childCall![1]?.extraFormData).toEqual({});

  // The out-of-scope descendant's cleared mask is applied too, so the other
  // tab's charts no longer filter on a Texas value the UK parent excludes.
  const outOfScopeCall = updateDataMaskSpy.mock.calls.find(
    call => call[0] === outOfScopeChildId,
  );
  expect(outOfScopeCall).toBeDefined();
  expect(outOfScopeCall![1]?.filterState?.value).toEqual(null);
  expect(outOfScopeCall![1]?.extraFormData).toEqual({});

  updateDataMaskSpy.mockRestore();
});

test('a persisted parent value does not cascade-clear a persisted child on load', async () => {
  setupCascadeChartData();
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');

  const state = createCascadeState();
  // Parent and child both hold persisted values. On mount the parent re-emits
  // its saved mask (empty extraFormData first, then its clauses); those
  // synchronization emissions are not user changes and must not cascade-clear
  // the child with no user action.
  const props = createOpenedBarProps();
  renderFilterBar(props, state);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  await act(async () => {
    await userEvent.click(applyBtn);
  });

  // No dependency changed, so nothing is re-applied: the child keeps its
  // persisted New York value and is not dispatched.
  const childCall = updateDataMaskSpy.mock.calls.find(
    call => call[0] === childId,
  );
  expect(childCall).toBeUndefined();

  updateDataMaskSpy.mockRestore();
});

test('an out-of-scope descendant cleared by a cascade stays cleared when its tab returns', async () => {
  setupCascadeChartData();
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const outOfScopeChildId = 'NATIVE_FILTER-cascade-neighborhood';
  const dashboardLayoutWithTabs = {
    ROOT_ID: { id: 'ROOT_ID', type: 'ROOT', children: ['TABS-1'] },
    'TABS-1': {
      id: 'TABS-1',
      type: 'TABS',
      children: ['TAB-active', 'TAB-inactive'],
    },
    'TAB-active': {
      id: 'TAB-active',
      type: 'TAB',
      children: ['CHART_ROW-1'],
      meta: { text: 'Active Tab' },
      parents: ['ROOT_ID', 'TABS-1'],
    },
    'TAB-inactive': {
      id: 'TAB-inactive',
      type: 'TAB',
      children: ['CHART_ROW-2'],
      meta: { text: 'Inactive Tab' },
      parents: ['ROOT_ID', 'TABS-1'],
    },
    'CHART_ROW-1': {
      id: 'CHART_ROW-1',
      type: 'CHART',
      meta: { chartId: 18 },
      parents: ['ROOT_ID', 'TABS-1', 'TAB-active'],
    },
    'CHART_ROW-2': {
      id: 'CHART_ROW-2',
      type: 'CHART',
      meta: { chartId: 19 },
      parents: ['ROOT_ID', 'TABS-1', 'TAB-inactive'],
    },
  };

  const outOfScopeChildFilter = createFilter({
    id: outOfScopeChildId,
    name: 'Neighborhood',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'neighborhood' } }],
    cascadeParentIds: [parentId],
    controlValues: { enableEmptyFilter: false },
    chartsInScope: [19],
  });

  const state = createCascadeState();
  state.dashboardLayout = {
    present: dashboardLayoutWithTabs,
    past: [],
    future: [],
  } as unknown as typeof state.dashboardLayout;
  state.dashboardState = {
    ...state.dashboardState,
    activeTabs: ['TAB-active'],
  };
  state.nativeFilters = {
    ...state.nativeFilters,
    filters: {
      ...state.nativeFilters.filters,
      [outOfScopeChildId]: outOfScopeChildFilter,
    } as typeof state.nativeFilters.filters,
  };
  state.dashboardInfo = {
    ...state.dashboardInfo,
    metadata: {
      ...state.dashboardInfo.metadata,
      native_filter_configuration: [
        ...state.dashboardInfo.metadata.native_filter_configuration,
        outOfScopeChildFilter,
      ],
    },
  };
  state.dataMask = {
    ...state.dataMask,
    [outOfScopeChildId]: createDataMask(outOfScopeChildId, ['Texas'], {
      filters: [{ col: 'neighborhood', op: 'IN', val: ['Texas'] }],
    }),
  } as typeof state.dataMask;

  const store: Store = createStore(state, reducerIndex);
  const props = createOpenedBarProps();
  renderFilterBar(props, undefined, store);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Change the in-scope parent from USA to UK.
  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
  const parentSelect = within(parentFormItem).getByRole('combobox');
  await act(async () => {
    await userEvent.click(parentSelect);
  });
  const ukOption = await screen.findByText('UK');
  await act(async () => {
    await userEvent.click(ukOption);
  });

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Apply on the active tab commits the out-of-scope descendant's clear
  // right away, not only once its tab is visited.
  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  expect(applyBtn).not.toBeDisabled();
  await act(async () => {
    await userEvent.click(applyBtn);
  });
  const outOfScopeCall = updateDataMaskSpy.mock.calls.find(
    call => call[0] === outOfScopeChildId,
  );
  expect(outOfScopeCall).toBeDefined();
  expect(outOfScopeCall![1]?.filterState?.value).toEqual(null);
  expect(outOfScopeCall![1]?.extraFormData).toEqual({});
  expect(
    (store.getState() as RootState).dataMask[outOfScopeChildId]?.extraFormData,
  ).toEqual({});

  // Switching to the descendant's tab shows it cleared, and there is no
  // second staged change left to apply there.
  await act(async () => {
    store.dispatch(setActiveTabs(['TAB-inactive']));
    jest.advanceTimersByTime(1000);
  });

  const neighborhoodLabel = await screen.findByText('Neighborhood');
  const neighborhoodFormItem = neighborhoodLabel.closest(
    '.ant-form-item',
  ) as HTMLElement;
  expect(within(neighborhoodFormItem).queryByText('Texas')).toBeNull();
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();

  updateDataMaskSpy.mockRestore();
});

test('a parent change discards what the user was typing in a dependent filter with no default', async () => {
  // The latch is not only about resolving a default: it is what tells the
  // plugin to drop the view state the parent's old value scoped. A child with
  // nothing to resolve still has a pending debounce, a search term and text in
  // its box, and none of it belongs to the parent's new value.
  setupCascadeCityData({ USA: ['New York'], UK: ['London'] });
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');

  const likeChildId = 'NATIVE_FILTER-cascade-like-city';
  const likeChild = createFilter({
    id: likeChildId,
    name: 'City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    controlValues: { operatorType: 'ilike_contains' },
    defaultDataMask: { filterState: { value: null }, extraFormData: {} },
    chartsInScope: [18],
  });
  const baseState = createCascadeState();
  const state = {
    ...baseState,
    nativeFilters: {
      filters: {
        [parentId]: baseState.nativeFilters.filters[parentId],
        [likeChildId]: likeChild,
      },
      filtersState: {},
    },
    dashboardInfo: {
      ...baseState.dashboardInfo,
      metadata: {
        native_filter_configuration: [
          baseState.dashboardInfo.metadata.native_filter_configuration[0],
          likeChild,
        ],
        chart_configuration: {},
      },
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [likeChildId]: createDataMask(likeChildId, ['New'], {
        filters: [{ col: 'city', op: 'ILIKE', val: '%New%' }],
      }),
    },
  };

  renderFilterBar(createOpenedBarProps(), state);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const input = screen.getByPlaceholderText('Type to search (contains)...');
  fireEvent.change(input, { target: { value: 'Mar' } });

  // The parent changes while that text is still only a pending debounce.
  await changeCountryToUk();
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  expect(
    screen.getByPlaceholderText('Type to search (contains)...'),
  ).toHaveValue('');

  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });

  const childCall = updateDataMaskSpy.mock.calls
    .filter(call => call[0] === likeChildId)
    .at(-1);
  expect(childCall).toBeDefined();
  expect(childCall![1]?.filterState?.value).toBeNull();
  expect(childCall![1]?.extraFormData).toEqual({});
  updateDataMaskSpy.mockRestore();
});

test('a dependent filter left on a cascade-staged value stays empty when the dashboard is reloaded', async () => {
  // What a reload rehydrates after a cascade whose latch nobody consumed: the
  // parent at its new value, the child staged empty. The latch itself is gone
  // with the page, so the child's own initialization is all that is left -- and
  // it must not take that as licence to apply the configured default against
  // whichever options are on hand.
  fetchMock.removeRoutes();
  fetchMock.post('glob:*/api/v1/chart/data', async ({ options }) => {
    if (String(options.body).includes('"city"')) {
      return {
        result: [
          {
            data: [{ city: 'London' }],
            colnames: ['city'],
            coltypes: [1],
            applied_filters: [],
          },
        ],
      };
    }
    return {
      result: [
        {
          data: [{ country: 'USA' }, { country: 'UK' }],
          colnames: ['country'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    };
  });

  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const { defaultChildId, state } = createCascadeDefaultState('New York');
  // Country is UK, whose only city is London; the child's default is New York.
  state.dataMask = {
    ...state.dataMask,
    [parentId]: createDataMask(parentId, ['UK'], {
      filters: [{ col: 'country', op: 'IN', val: ['UK'] }],
    }),
    [defaultChildId]: createDataMask(defaultChildId, null, {}),
  } as typeof state.dataMask;

  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);
  await act(async () => {
    jest.advanceTimersByTime(2000);
  });

  // It stays empty. A required filter with no value still emits its
  // block-everything clause, so what matters is that no dispatch carries the
  // default the parent's new value excludes.
  updateDataMaskSpy.mock.calls
    .filter(call => call[0] === defaultChildId)
    .forEach(([, dataMask]) => {
      expect(dataMask?.filterState?.value).toBeNull();
    });
  expect(
    (store.getState() as RootState).dataMask[defaultChildId]?.filterState
      ?.value,
  ).toBeNull();
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
  updateDataMaskSpy.mockRestore();
});

test('an out-of-scope descendant with a default resolves it when its tab returns', async () => {
  // Same shape as the test above, but this descendant has a configured
  // default, so the cascade stages it pending its own resolution instead of
  // settling it empty from a tab where nothing can check its options.
  fetchMock.removeRoutes();
  fetchMock.post('glob:*/api/v1/chart/data', async ({ options }) => {
    const body = String(options.body);
    if (body.includes('"neighborhood"')) {
      return {
        result: [
          {
            data: [{ neighborhood: 'Texas' }, { neighborhood: 'Austin' }],
            colnames: ['neighborhood'],
            coltypes: [1],
            applied_filters: [],
          },
        ],
      };
    }
    return {
      result: [
        {
          data: [{ country: 'USA' }, { country: 'UK' }],
          colnames: ['country'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    };
  });
  const dashboardLayoutWithTabs = {
    ROOT_ID: { id: 'ROOT_ID', type: 'ROOT', children: ['TABS-1'] },
    'TABS-1': {
      id: 'TABS-1',
      type: 'TABS',
      children: ['TAB-active', 'TAB-inactive'],
    },
    'TAB-active': {
      id: 'TAB-active',
      type: 'TAB',
      children: ['CHART_ROW-1'],
      meta: { text: 'Active Tab' },
      parents: ['ROOT_ID', 'TABS-1'],
    },
    'TAB-inactive': {
      id: 'TAB-inactive',
      type: 'TAB',
      children: ['CHART_ROW-2'],
      meta: { text: 'Inactive Tab' },
      parents: ['ROOT_ID', 'TABS-1'],
    },
    'CHART_ROW-1': {
      id: 'CHART_ROW-1',
      type: 'CHART',
      meta: { chartId: 18 },
      parents: ['ROOT_ID', 'TABS-1', 'TAB-active'],
    },
    'CHART_ROW-2': {
      id: 'CHART_ROW-2',
      type: 'CHART',
      meta: { chartId: 19 },
      parents: ['ROOT_ID', 'TABS-1', 'TAB-inactive'],
    },
  };

  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  const outOfScopeChildId = 'NATIVE_FILTER-cascade-neighborhood';
  const outOfScopeChildFilter = createFilter({
    id: outOfScopeChildId,
    name: 'Neighborhood',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'neighborhood' } }],
    cascadeParentIds: [parentId],
    controlValues: { enableEmptyFilter: false },
    defaultDataMask: {
      filterState: { value: ['Texas'] },
      extraFormData: {
        filters: [{ col: 'neighborhood', op: 'IN', val: ['Texas'] }],
      },
    },
    chartsInScope: [19],
  });

  const state = createCascadeState();
  state.dashboardLayout = {
    present: dashboardLayoutWithTabs,
    past: [],
    future: [],
  } as unknown as typeof state.dashboardLayout;
  state.dashboardState = {
    ...state.dashboardState,
    activeTabs: ['TAB-active'],
  };
  state.nativeFilters = {
    ...state.nativeFilters,
    filters: {
      ...state.nativeFilters.filters,
      [outOfScopeChildId]: outOfScopeChildFilter,
    } as typeof state.nativeFilters.filters,
  };
  state.dashboardInfo = {
    ...state.dashboardInfo,
    metadata: {
      ...state.dashboardInfo.metadata,
      native_filter_configuration: [
        ...state.dashboardInfo.metadata.native_filter_configuration,
        outOfScopeChildFilter,
      ],
    },
  };
  state.dataMask = {
    ...state.dataMask,
    [outOfScopeChildId]: createDataMask(outOfScopeChildId, ['Texas'], {
      filters: [{ col: 'neighborhood', op: 'IN', val: ['Texas'] }],
    }),
  } as typeof state.dataMask;

  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  await changeCountryToUk();

  const applyBtn = screen.getByTestId(getTestId('apply-button'));
  expect(applyBtn).not.toBeDisabled();
  await act(async () => {
    await userEvent.click(applyBtn);
  });

  // Applied as cleared, not as pending: the other tab's charts drop the stale
  // clause immediately, and if this descendant is never visited again -- or
  // the dashboard is reloaded first -- what is persisted reads as empty rather
  // than as a filter still waiting to apply its default. The latch is what
  // brings the default back, below.
  const outOfScopeCall = updateDataMaskSpy.mock.calls.find(
    call => call[0] === outOfScopeChildId,
  );
  expect(outOfScopeCall).toBeDefined();
  expect(outOfScopeCall![1]?.filterState?.value).toBeNull();
  expect(outOfScopeCall![1]?.extraFormData).toEqual({});

  // Its tab returns: the options load under the new parent value and still
  // offer the default, so the filter comes back to it.
  await act(async () => {
    store.dispatch(setActiveTabs(['TAB-inactive']));
    jest.advanceTimersByTime(1000);
  });

  await waitFor(() => {
    expect(
      (store.getState() as RootState).dataMask[outOfScopeChildId]?.filterState
        ?.value,
    ).toEqual(['Texas']);
  });

  updateDataMaskSpy.mockRestore();
});

test('a search typed while the re-scoped options load does not decide whether the default survives', async () => {
  const searchChildId = 'NATIVE_FILTER-cascade-window-city';
  const searchChild = createFilter({
    id: searchChildId,
    name: 'City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    controlValues: { searchAllOptions: true, multiSelect: true },
    defaultDataMask: {
      filterState: { value: ['London'] },
      extraFormData: { filters: [{ col: 'city', op: 'IN', val: ['London'] }] },
    },
    chartsInScope: [18],
  });

  // The unsearched UK request is held, so the child is still waiting for its
  // re-scoped options when the user types.
  let releaseUkCities: () => void = () => {};
  const ukCities = new Promise<void>(resolve => {
    releaseUkCities = resolve;
  });
  fetchMock.removeRoutes();
  fetchMock.post('glob:*/api/v1/chart/data', async ({ options }) => {
    const body = String(options.body);
    if (!body.includes('"city"')) {
      return {
        result: [
          {
            data: [{ country: 'USA' }, { country: 'UK' }],
            colnames: ['country'],
            coltypes: [1],
            applied_filters: [],
          },
        ],
      };
    }
    const searched = body.includes('%york%');
    if (!searched && body.includes('"UK"')) {
      await ukCities;
    }
    const cities = searched
      ? ['New York']
      : body.includes('"UK"')
        ? ['London']
        : ['New York'];
    return {
      result: [
        {
          data: cities.map(city => ({ city })),
          colnames: ['city'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    };
  });

  const baseState = createCascadeState();
  const state = {
    ...baseState,
    nativeFilters: {
      filters: {
        [parentId]: baseState.nativeFilters.filters[parentId],
        [searchChildId]: searchChild,
      },
      filtersState: {},
    },
    dashboardInfo: {
      ...baseState.dashboardInfo,
      metadata: {
        native_filter_configuration: [
          baseState.dashboardInfo.metadata.native_filter_configuration[0],
          searchChild,
        ],
        chart_configuration: {},
      },
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [searchChildId]: createDataMask(searchChildId, ['New York'], {
        filters: [{ col: 'city', op: 'IN', val: ['New York'] }],
      }),
    },
  };

  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await changeCountryToUk();

  // The child is mid-reload. The user searches it.
  const cityFormItem = screen
    .getByText('City')
    .closest('.ant-form-item') as HTMLElement;
  await act(async () => {
    await userEvent.type(within(cityFormItem).getByRole('combobox'), 'york');
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // Let the unsearched response land too.
  await act(async () => {
    releaseUkCities();
    jest.advanceTimersByTime(1000);
  });

  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });

  // London is a UK city. A search the user ran in the window must not be what
  // decides the default is gone.
  await waitFor(() => {
    expect(
      (store.getState() as RootState).dataMask[searchChildId]?.filterState
        ?.value,
    ).toEqual(['London']);
  });
});

test('a search the user ran does not decide whether a dependent default survives its parent', async () => {
  // A server-side search scopes the options the filter is offered. If it is
  // still in place when the parent changes, the re-scoped options are fetched
  // through it, and the default is then judged absent because the search
  // excluded it rather than because the new parent value does.
  const searchChildId = 'NATIVE_FILTER-cascade-search-city';
  const searchChild = createFilter({
    id: searchChildId,
    name: 'City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    controlValues: { searchAllOptions: true, multiSelect: true },
    defaultDataMask: {
      filterState: { value: ['London'] },
      extraFormData: { filters: [{ col: 'city', op: 'IN', val: ['London'] }] },
    },
    chartsInScope: [18],
  });

  fetchMock.removeRoutes();
  fetchMock.post('glob:*/api/v1/chart/data', async ({ options }) => {
    const body = String(options.body);
    if (!body.includes('"city"')) {
      return {
        result: [
          {
            data: [{ country: 'USA' }, { country: 'UK' }],
            colnames: ['country'],
            coltypes: [1],
            applied_filters: [],
          },
        ],
      };
    }
    // A searched request only ever offers what the search matches, whichever
    // country is selected. London is not one of them.
    const cities = body.includes('%york%')
      ? ['New York']
      : body.includes('"UK"')
        ? ['London']
        : ['New York'];
    return {
      result: [
        {
          data: cities.map(city => ({ city })),
          colnames: ['city'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    };
  });

  const baseState = createCascadeState();
  const state = {
    ...baseState,
    nativeFilters: {
      filters: {
        [parentId]: baseState.nativeFilters.filters[parentId],
        [searchChildId]: searchChild,
      },
      filtersState: {},
    },
    dashboardInfo: {
      ...baseState.dashboardInfo,
      metadata: {
        native_filter_configuration: [
          baseState.dashboardInfo.metadata.native_filter_configuration[0],
          searchChild,
        ],
        chart_configuration: {},
      },
    },
    dataMask: {
      [parentId]: createDataMask(parentId, ['USA'], {
        filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
      }),
      [searchChildId]: createDataMask(searchChildId, ['New York'], {
        filters: [{ col: 'city', op: 'IN', val: ['New York'] }],
      }),
    },
  };

  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  // The user searches the child, which narrows its options server-side.
  const cityFormItem = screen
    .getByText('City')
    .closest('.ant-form-item') as HTMLElement;
  await act(async () => {
    await userEvent.type(within(cityFormItem).getByRole('combobox'), 'york');
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await changeCountryToUk();
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });

  // London is a UK city, so the default comes back: the search was dropped
  // before the options the default is judged against were fetched.
  await waitFor(() => {
    expect(
      (store.getState() as RootState).dataMask[searchChildId]?.filterState
        ?.value,
    ).toEqual(['London']);
  });
});

// What a Markdown link to this dashboard does when it changes the parent: it
// writes the parent's new mask and the child's staged mask straight to the
// applied state, then asks the bar to re-initialize the child.
async function followLinkToUk(
  store: Store,
  stagedChildId: string,
  stagedValue: unknown,
) {
  await act(async () => {
    store.dispatch(
      dataMaskActions.updateDataMask(stagedChildId, {
        extraFormData: {},
        filterState: { value: stagedValue },
      }),
    );
    store.dispatch(
      dataMaskActions.updateDataMask(
        parentId,
        createDataMask(parentId, ['UK'], {
          filters: [{ col: 'country', op: 'IN', val: ['UK'] }],
        }),
      ),
    );
    requestCascadeReinit([stagedChildId]);
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
}

test('a dependent cleared by a Markdown link resolves its configured default without Apply', async () => {
  setupCascadeCityData({
    USA: ['New York', 'London'],
    UK: ['London', 'Manchester'],
  });
  const { defaultChildId, state } = createCascadeDefaultState('London');
  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await followLinkToUk(store, defaultChildId, null);

  await waitFor(() => {
    expect(
      (store.getState() as RootState).dataMask[defaultChildId]?.filterState
        ?.value,
    ).toEqual(['London']);
  });
  expect(
    (store.getState() as RootState).dataMask[defaultChildId]?.extraFormData
      ?.filters,
  ).toEqual([{ col: 'city', op: 'IN', val: ['London'] }]);
});

test('a defaultToFirstItem dependent cleared by a Markdown link applies the first option of the new scope without Apply', async () => {
  setupCascadeCityData({ USA: ['Champaign'], UK: ['London', 'Manchester'] });
  const defaultFirstChildId = 'NATIVE_FILTER-cascade-default-first';
  const defaultFirstChild = createFilter({
    id: defaultFirstChildId,
    name: 'Default City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    controlValues: { defaultToFirstItem: true },
    chartsInScope: [18],
  });
  const baseState = createCascadeState();
  const store: Store = createStore(
    {
      ...baseState,
      nativeFilters: {
        filters: {
          [parentId]: baseState.nativeFilters.filters[parentId],
          [defaultFirstChildId]: defaultFirstChild,
        },
        filtersState: {},
      },
      dashboardInfo: {
        ...baseState.dashboardInfo,
        metadata: {
          native_filter_configuration: [
            baseState.dashboardInfo.metadata.native_filter_configuration[0],
            defaultFirstChild,
          ],
          chart_configuration: {},
        },
      },
      dataMask: {
        [parentId]: createDataMask(parentId, ['USA'], {
          filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
        }),
        [defaultFirstChildId]: createDataMask(
          defaultFirstChildId,
          ['Champaign'],
          { filters: [{ col: 'city', op: 'IN', val: ['Champaign'] }] },
        ),
      },
    },
    reducerIndex,
  );
  renderFilterBar(createOpenedBarProps(), undefined, store);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await followLinkToUk(store, defaultFirstChildId, undefined);

  await waitFor(() => {
    expect(
      (store.getState() as RootState).dataMask[defaultFirstChildId]?.filterState
        ?.value,
    ).toEqual(['London']);
  });
  expect(
    (store.getState() as RootState).dataMask[defaultFirstChildId]?.extraFormData
      ?.filters,
  ).toEqual([{ col: 'city', op: 'IN', val: ['London'] }]);
});

const autoSelectChildId = 'NATIVE_FILTER-cascade-auto-city';

/**
 * A Country parent and an auto-select City child. City options are looked up
 * per country in `citiesByCountry`; a country whose entry is a promise holds
 * its response back until the promise resolves.
 */
function setupAutoSelectCascade({
  childValue,
  childAutoSelected = false,
  childPending = false,
  required = false,
  parentValue = ['USA'],
  citiesByCountry,
  observeStore = false,
}: {
  observeStore?: boolean;
  childValue: unknown;
  childAutoSelected?: boolean;
  childPending?: boolean;
  required?: boolean;
  parentValue?: string[] | null;
  citiesByCountry: Record<string, string[] | Promise<string[]>>;
}) {
  fetchMock.removeRoutes();
  fetchMock.post('glob:*/api/v1/chart/data', async ({ options }) => {
    const body = String(options.body);
    if (!body.includes('"city"')) {
      return {
        result: [
          {
            data: [{ country: 'USA' }, { country: 'UK' }],
            colnames: ['country'],
            coltypes: [1],
            applied_filters: [],
          },
        ],
      };
    }
    const country =
      Object.keys(citiesByCountry).find(
        name => name && body.includes(`"${name}"`),
      ) ?? '';
    const cities = await (citiesByCountry[country] ?? citiesByCountry.USA);
    return {
      result: [
        {
          data: cities.map(city => ({ city })),
          colnames: ['city'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    };
  });

  const baseState = createCascadeState();
  // Single-select, so picking another country replaces the current one.
  const parentFilter = {
    ...baseState.nativeFilters.filters[parentId],
    controlValues: { multiSelect: false },
  };
  const autoSelectChild = createFilter({
    id: autoSelectChildId,
    name: 'Auto City',
    filterType: 'filter_select',
    targets: [{ datasetId: 7, column: { name: 'city' } }],
    cascadeParentIds: [parentId],
    controlValues: { autoSelectSingleValue: true, enableEmptyFilter: required },
    chartsInScope: [18],
  });
  const childMask = createDataMask(
    autoSelectChildId,
    childValue,
    Array.isArray(childValue)
      ? { filters: [{ col: 'city', op: 'IN', val: childValue }] }
      : {},
  );
  if (childAutoSelected) {
    (childMask.filterState as Record<string, unknown>).autoSelected = true;
  }
  if (childPending) {
    (childMask.filterState as Record<string, unknown>).autoSelectPending = true;
  }
  const state = {
    ...baseState,
    nativeFilters: {
      filters: {
        [parentId]: parentFilter,
        [autoSelectChildId]: autoSelectChild,
      },
      filtersState: {},
    },
    dashboardInfo: {
      ...baseState.dashboardInfo,
      metadata: {
        native_filter_configuration: [parentFilter, autoSelectChild],
        chart_configuration: {},
      },
    },
    dataMask: {
      [parentId]: createDataMask(
        parentId,
        parentValue,
        parentValue?.length
          ? { filters: [{ col: 'country', op: 'IN', val: parentValue }] }
          : {},
      ),
      [autoSelectChildId]: childMask,
    },
  };
  const store: Store = createStore(state, reducerIndex);
  renderFilterBar(createOpenedBarProps(), undefined, store, observeStore);
  return store;
}

const appliedChildState = (store: Store) =>
  (store.getState() as RootState).dataMask[autoSelectChildId];

async function selectParentCountry(country: string) {
  const parentLabel = await screen.findByText('Country');
  const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
  const parentInput = await within(parentFormItem).findByRole('combobox');
  await act(async () => {
    await userEvent.click(parentInput);
  });
  const option = await screen.findByText(country);
  await act(async () => {
    await userEvent.click(option);
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
}

test('automatic initialization and cascading do not update DashboardPage during FilterBar render', async () => {
  const consoleError = jest
    .spyOn(console, 'error')
    .mockImplementation(() => {});
  try {
    const store = setupAutoSelectCascade({
      childValue: undefined,
      observeStore: true,
      citiesByCountry: { USA: ['Champaign'], UK: ['London'] },
    });
    await act(async () => {
      jest.advanceTimersByTime(1000);
    });
    await waitFor(() =>
      expect(appliedChildState(store)?.filterState?.value).toEqual([
        'Champaign',
      ]),
    );
    await selectParentCountry('UK');
    await screen.findByText('London');
    expect(
      consoleError.mock.calls.filter(
        args =>
          String(args[0]).includes('Cannot update a component') &&
          (args[1] === 'DashboardPage' || args[2] === 'FilterBar'),
      ),
    ).toEqual([]);
  } finally {
    consoleError.mockRestore();
  }
});

test('an auto-select filter applies its only option on load without Apply', async () => {
  const logEventSpy = jest.spyOn(loggerActions, 'logEvent');
  const store = setupAutoSelectCascade({
    childValue: undefined,
    citiesByCountry: { USA: ['Champaign'] },
  });

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await waitFor(() => {
    expect(appliedChildState(store)?.filterState?.value).toEqual(['Champaign']);
  });
  expect(appliedChildState(store)?.filterState?.autoSelected).toBe(true);
  expect(appliedChildState(store)?.extraFormData?.filters).toEqual([
    { col: 'city', op: 'IN', val: ['Champaign'] },
  ]);
  expect(
    await screen.findByText('Selected automatically (only option)'),
  ).toBeInTheDocument();
  expect(logEventSpy).toHaveBeenCalledWith(
    LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECTED,
    { filter_id: autoSelectChildId, trigger: 'load' },
  );
  logEventSpy.mockRestore();
});

test('clearing an automatic pick with the clear icon is logged and stays cleared', async () => {
  const logEventSpy = jest.spyOn(loggerActions, 'logEvent');
  const store = setupAutoSelectCascade({
    childValue: ['Champaign'],
    childAutoSelected: true,
    citiesByCountry: { USA: ['Champaign'] },
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const childLabel = await screen.findByText('Auto City');
  const childFormItem = childLabel.closest('.ant-form-item') as HTMLElement;
  const clearIcon = await waitFor(() => {
    const icon = childFormItem.querySelector('.ant-select-clear');
    expect(icon).not.toBeNull();
    return icon as HTMLElement;
  });
  await act(async () => {
    await userEvent.click(clearIcon);
  });
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });

  expect(logEventSpy).toHaveBeenCalledWith(
    LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_CLEARED,
    { filter_id: autoSelectChildId },
  );
  expect(appliedChildState(store)?.filterState?.value).toBeNull();
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  expect(appliedChildState(store)?.filterState?.value).toBeNull();
  logEventSpy.mockRestore();
});

test('an auto-select filter keeps a value restored from saved or shared state', async () => {
  const store = setupAutoSelectCascade({
    childValue: ['Urbana'],
    citiesByCountry: { USA: ['Champaign'] },
  });

  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  expect(appliedChildState(store)?.filterState?.value).toEqual(['Urbana']);
  expect(appliedChildState(store)?.filterState?.autoSelected).toBeFalsy();
});

test('an auto-select pick after a parent change is staged and applied with Apply', async () => {
  const logEventSpy = jest.spyOn(loggerActions, 'logEvent');
  const store = setupAutoSelectCascade({
    childValue: ['Champaign'],
    childAutoSelected: true,
    citiesByCountry: { USA: ['Champaign'], UK: ['London'] },
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await selectParentCountry('UK');

  // The pick is staged: the charts still use the applied Champaign.
  await screen.findByText('London');
  expect(appliedChildState(store)?.filterState?.value).toEqual(['Champaign']);

  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });

  expect(appliedChildState(store)?.filterState?.value).toEqual(['London']);
  expect(appliedChildState(store)?.filterState?.autoSelected).toBe(true);
  expect(appliedChildState(store)?.extraFormData?.filters).toEqual([
    { col: 'city', op: 'IN', val: ['London'] },
  ]);
  expect(logEventSpy).toHaveBeenCalledWith(
    LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECTED,
    { filter_id: autoSelectChildId, trigger: 'parent_change' },
  );
  logEventSpy.mockRestore();
});

test('a parent change that leaves several options clears the automatic pick', async () => {
  const store = setupAutoSelectCascade({
    childValue: ['Champaign'],
    childAutoSelected: true,
    citiesByCountry: { USA: ['Champaign'], UK: ['London', 'Leeds'] },
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await selectParentCountry('UK');

  expect(
    await screen.findByText(
      'Automatic selection cleared: more than one option is available',
    ),
  ).toBeInTheDocument();
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });

  expect(appliedChildState(store)?.filterState?.value).toBeNull();
  expect(appliedChildState(store)?.filterState?.autoSelected).toBeFalsy();
  expect(appliedChildState(store)?.extraFormData).toEqual({});
});

test('an auto-select child applied before its options load commits the value it settles on', async () => {
  let releaseUkCities: (cities: string[]) => void = () => {};
  const ukCities = new Promise<string[]>(resolve => {
    releaseUkCities = resolve;
  });
  const store = setupAutoSelectCascade({
    childValue: ['Champaign'],
    childAutoSelected: true,
    citiesByCountry: { USA: ['Champaign'], UK: ukCities },
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  await selectParentCountry('UK');
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });
  expect(appliedChildState(store)?.filterState?.value).toBeUndefined();
  expect(appliedChildState(store)?.filterState?.autoSelectPending).toBe(true);

  await act(async () => {
    releaseUkCities(['London']);
    jest.advanceTimersByTime(1000);
  });

  await waitFor(() => {
    expect(appliedChildState(store)?.filterState?.value).toEqual(['London']);
  });
  expect(appliedChildState(store)?.filterState?.autoSelectPending).toBe(
    undefined,
  );
});

test.each([
  { required: false, neighborhoods: ['Only neighborhood'] },
  { required: true, neighborhoods: ['Only neighborhood'] },
  {
    required: true,
    neighborhoods: ['First neighborhood', 'Second neighborhood'],
  },
  { required: true, neighborhoods: [] },
])(
  'an out-of-scope auto-select descendant evaluates when its tab returns (required: $required, options: $neighborhoods)',
  async ({ required, neighborhoods }) => {
    fetchMock.removeRoutes();
    fetchMock.post('glob:*/api/v1/chart/data', ({ options }) => ({
      result: [
        {
          data: String(options.body).includes('"neighborhood"')
            ? neighborhoods.map(neighborhood => ({ neighborhood }))
            : [{ country: 'USA' }, { country: 'UK' }],
          colnames: [],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    }));
    const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
    const outOfScopeChildId = 'NATIVE_FILTER-cascade-neighborhood';
    const dashboardLayoutWithTabs = {
      ROOT_ID: { id: 'ROOT_ID', type: 'ROOT', children: ['TABS-1'] },
      'TABS-1': {
        id: 'TABS-1',
        type: 'TABS',
        children: ['TAB-active', 'TAB-inactive'],
      },
      'TAB-active': {
        id: 'TAB-active',
        type: 'TAB',
        children: ['CHART_ROW-1'],
        meta: { text: 'Active Tab' },
        parents: ['ROOT_ID', 'TABS-1'],
      },
      'TAB-inactive': {
        id: 'TAB-inactive',
        type: 'TAB',
        children: ['CHART_ROW-2'],
        meta: { text: 'Inactive Tab' },
        parents: ['ROOT_ID', 'TABS-1'],
      },
      'CHART_ROW-1': {
        id: 'CHART_ROW-1',
        type: 'CHART',
        meta: { chartId: 18 },
        parents: ['ROOT_ID', 'TABS-1', 'TAB-active'],
      },
      'CHART_ROW-2': {
        id: 'CHART_ROW-2',
        type: 'CHART',
        meta: { chartId: 19 },
        parents: ['ROOT_ID', 'TABS-1', 'TAB-inactive'],
      },
    };

    const outOfScopeChildFilter = createFilter({
      id: outOfScopeChildId,
      name: 'Neighborhood',
      filterType: 'filter_select',
      targets: [{ datasetId: 7, column: { name: 'neighborhood' } }],
      cascadeParentIds: [parentId],
      controlValues: {
        autoSelectSingleValue: true,
        enableEmptyFilter: required,
      },
      chartsInScope: [19],
    });

    const state = createCascadeState();
    state.dashboardLayout = {
      present: dashboardLayoutWithTabs,
      past: [],
      future: [],
    } as unknown as typeof state.dashboardLayout;
    state.dashboardState = {
      ...state.dashboardState,
      activeTabs: ['TAB-active'],
    };
    state.nativeFilters = {
      ...state.nativeFilters,
      filters: {
        ...state.nativeFilters.filters,
        [outOfScopeChildId]: outOfScopeChildFilter,
      } as typeof state.nativeFilters.filters,
    };
    state.dashboardInfo = {
      ...state.dashboardInfo,
      metadata: {
        ...state.dashboardInfo.metadata,
        native_filter_configuration: [
          ...state.dashboardInfo.metadata.native_filter_configuration,
          outOfScopeChildFilter,
        ],
      },
    };
    state.dataMask = {
      ...state.dataMask,
      [outOfScopeChildId]: createDataMask(outOfScopeChildId, ['Texas'], {
        filters: [{ col: 'neighborhood', op: 'IN', val: ['Texas'] }],
      }),
    } as typeof state.dataMask;

    const store: Store = createStore(state, reducerIndex);
    const props = createOpenedBarProps();
    renderFilterBar(props, undefined, store);

    await act(async () => {
      jest.advanceTimersByTime(1000);
    });

    updateDataMaskSpy.mockClear();
    // Change the in-scope parent from USA to UK.
    const parentLabel = await screen.findByText('Country');
    const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
    const parentSelect = within(parentFormItem).getByRole('combobox');
    await act(async () => {
      await userEvent.click(parentSelect);
    });
    const ukOption = await screen.findByText('UK');
    await act(async () => {
      await userEvent.click(ukOption);
    });

    await act(async () => {
      jest.advanceTimersByTime(1000);
    });

    // Apply on the active tab commits the out-of-scope descendant's clear
    // right away, not only once its tab is visited.
    const applyBtn = screen.getByTestId(getTestId('apply-button'));
    expect(applyBtn).not.toBeDisabled();
    await act(async () => {
      await userEvent.click(applyBtn);
    });
    const outOfScopeCall = updateDataMaskSpy.mock.calls.find(
      call => call[0] === outOfScopeChildId,
    );
    expect(outOfScopeCall).toBeDefined();
    expect(outOfScopeCall![1]?.filterState?.value).toBeUndefined();
    expect(outOfScopeCall![1]?.filterState?.autoSelectPending).toBe(true);
    expect(outOfScopeCall![1]?.extraFormData).toEqual({});
    expect(
      (store.getState() as RootState).dataMask[outOfScopeChildId]
        ?.extraFormData,
    ).toEqual({});

    // Switching to the descendant's tab shows it cleared, and there is no
    // second staged change left to apply there.
    await act(async () => {
      store.dispatch(setActiveTabs(['TAB-inactive']));
      jest.advanceTimersByTime(1000);
    });

    const neighborhoodLabel = await screen.findByText('Neighborhood');
    const neighborhoodFormItem = neighborhoodLabel.closest(
      '.ant-form-item',
    ) as HTMLElement;
    expect(within(neighborhoodFormItem).queryByText('Texas')).toBeNull();
    await waitFor(() =>
      expect(
        (store.getState() as RootState).dataMask[outOfScopeChildId]?.filterState
          ?.autoSelectPending,
      ).toBeUndefined(),
    );
    expect(
      (store.getState() as RootState).dataMask[outOfScopeChildId]?.filterState
        ?.autoSelectEvaluated,
    ).toBe(true);

    expect(
      (store.getState() as RootState).dataMask[outOfScopeChildId]?.filterState
        ?.value,
    ).toEqual(neighborhoods.length === 1 ? neighborhoods : null);
    if (neighborhoods.length !== 1) {
      expect(
        (store.getState() as RootState).dataMask[outOfScopeChildId]
          ?.extraFormData,
      ).toEqual({});
      expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
    }
    if (neighborhoods.length > 1) {
      await act(async () => {
        await userEvent.click(
          within(neighborhoodFormItem).getByRole('combobox'),
        );
      });
      const option = await screen.findByText(neighborhoods[0]);
      await act(async () => {
        await userEvent.click(option);
        jest.advanceTimersByTime(1000);
      });
      expect(
        (store.getState() as RootState).dataMask[outOfScopeChildId]
          ?.extraFormData,
      ).toEqual({});
      await act(async () => {
        await userEvent.click(screen.getByTestId(getTestId('apply-button')));
        jest.advanceTimersByTime(1000);
      });
      expect(
        (store.getState() as RootState).dataMask[outOfScopeChildId]
          ?.extraFormData?.filters,
      ).toEqual([{ col: 'neighborhood', op: 'IN', val: [neighborhoods[0]] }]);
    }
    updateDataMaskSpy.mockRestore();
  },
);

test.each([[['Champaign', 'Urbana']], [[]]])(
  'an initial auto-select evaluation with %j applies its completion marker',
  async cities => {
    const store = setupAutoSelectCascade({
      childValue: undefined,
      citiesByCountry: { USA: cities },
    });
    await act(async () => jest.advanceTimersByTime(1000));
    await waitFor(() =>
      expect(appliedChildState(store)?.filterState?.autoSelectEvaluated).toBe(
        true,
      ),
    );
    expect(appliedChildState(store)?.filterState?.value).toBeNull();
    expect(appliedChildState(store)?.filterState?.autoSelected).toBeUndefined();
  },
);

test('a required auto-select filter with several options stays unfiltered until Apply', async () => {
  const store = setupAutoSelectCascade({
    childValue: undefined,
    required: true,
    citiesByCountry: { USA: ['Champaign', 'Urbana'] },
  });
  await act(async () => jest.advanceTimersByTime(1000));
  await waitFor(() =>
    expect(appliedChildState(store)?.filterState?.autoSelectEvaluated).toBe(
      true,
    ),
  );
  expect(appliedChildState(store)?.filterState?.value).toBeNull();
  expect(appliedChildState(store)?.extraFormData).toEqual({});
  // An empty required filter cannot be applied. Selecting a valid option
  // remains staged until the viewer applies it.
  expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
  const childItem = screen
    .getByText('Auto City')
    .closest('.ant-form-item') as HTMLElement;
  await act(async () => {
    await userEvent.click(within(childItem).getByRole('combobox'));
  });
  const option = await screen.findByText('Champaign');
  await act(async () => {
    await userEvent.click(option);
    jest.advanceTimersByTime(1000);
  });
  expect(appliedChildState(store)?.extraFormData).toEqual({});
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
    jest.advanceTimersByTime(1000);
  });
  expect(appliedChildState(store)?.extraFormData?.filters).toEqual([
    { col: 'city', op: 'IN', val: ['Champaign'] },
  ]);
});

test.each([[['London', 'Leeds']], [[]]])(
  'a required auto-select child restored pending settles unfiltered with %j',
  async cities => {
    const store = setupAutoSelectCascade({
      childValue: undefined,
      childPending: true,
      required: true,
      citiesByCountry: { USA: cities },
    });
    await act(async () => jest.advanceTimersByTime(1000));
    await waitFor(() =>
      expect(appliedChildState(store)?.filterState?.autoSelectEvaluated).toBe(
        true,
      ),
    );
    expect(
      appliedChildState(store)?.filterState?.autoSelectPending,
    ).toBeUndefined();
    expect(appliedChildState(store)?.filterState?.value).toBeNull();
    expect(appliedChildState(store)?.extraFormData).toEqual({});
    expect(screen.getByTestId(getTestId('apply-button'))).toBeDisabled();
  },
);

test('an initially unset parent keeps a later sole-option cascade staged after an unchanged empty evaluation', async () => {
  const store = setupAutoSelectCascade({
    parentValue: null,
    childValue: undefined,
    citiesByCountry: {
      '': ['London', 'Leeds', 'Champaign'],
      UK: ['London', 'Leeds'],
      USA: ['Champaign'],
    },
  });
  await act(async () => jest.advanceTimersByTime(1000));
  await waitFor(() =>
    expect(appliedChildState(store)?.filterState?.autoSelectEvaluated).toBe(
      true,
    ),
  );
  expect(appliedChildState(store)?.filterState?.value).toBeNull();

  await selectParentCountry('UK');
  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
    jest.advanceTimersByTime(1000);
  });
  expect(
    (store.getState() as RootState).dataMask[parentId]?.filterState?.value,
  ).toEqual(['UK']);
  expect(appliedChildState(store)?.extraFormData).toEqual({});

  await selectParentCountry('USA');
  await screen.findByText('Champaign');
  // The charts retain the applied parent and empty child until Apply.
  expect(
    (store.getState() as RootState).dataMask[parentId]?.filterState?.value,
  ).toEqual(['UK']);
  expect(appliedChildState(store)?.filterState?.value).toBeNull();
  expect(appliedChildState(store)?.extraFormData).toEqual({});

  await act(async () => {
    await userEvent.click(screen.getByTestId(getTestId('apply-button')));
  });
  expect(
    (store.getState() as RootState).dataMask[parentId]?.filterState?.value,
  ).toEqual(['USA']);
  expect(appliedChildState(store)?.filterState?.value).toEqual(['Champaign']);
  expect(
    appliedChildState(store)?.filterState?.autoSelectPending,
  ).toBeUndefined();
  expect(appliedChildState(store)?.extraFormData?.filters).toEqual([
    { col: 'city', op: 'IN', val: ['Champaign'] },
  ]);
});

const requiredFirstResetId = 'NATIVE_FILTER-required-first-reset';

const tabbedLayoutWithInactiveChart = {
  ROOT_ID: { id: 'ROOT_ID', type: 'ROOT', children: ['TABS-1'] },
  'TABS-1': {
    id: 'TABS-1',
    type: 'TABS',
    children: ['TAB-active', 'TAB-inactive'],
  },
  'TAB-active': {
    id: 'TAB-active',
    type: 'TAB',
    children: ['CHART_ROW-1'],
    meta: { text: 'Active Tab' },
    parents: ['ROOT_ID', 'TABS-1'],
  },
  'TAB-inactive': {
    id: 'TAB-inactive',
    type: 'TAB',
    children: ['CHART_ROW-2'],
    meta: { text: 'Inactive Tab' },
    parents: ['ROOT_ID', 'TABS-1'],
  },
  'CHART_ROW-1': {
    id: 'CHART_ROW-1',
    type: 'CHART',
    meta: { chartId: 18 },
    parents: ['ROOT_ID', 'TABS-1', 'TAB-active'],
  },
  'CHART_ROW-2': {
    id: 'CHART_ROW-2',
    type: 'CHART',
    meta: { chartId: 19 },
    parents: ['ROOT_ID', 'TABS-1', 'TAB-inactive'],
  },
};

/**
 * Renders a required "Select first filter value by default" filter, waits
 * for its first value to be applied, and returns a helper that resets the
 * applied value the way re-hydrating the dashboard (previewing or restoring
 * a version) does.
 */
async function renderRequiredFirstFilter({
  rows = [{ report_date: '2026-12-08' }, { report_date: '2026-12-07' }],
  onInactiveTab = false,
  failWithStatus,
  enableEmptyFilter = true,
}: {
  rows?: Record<string, string>[];
  onInactiveTab?: boolean;
  failWithStatus?: number;
  enableEmptyFilter?: boolean;
} = {}) {
  // Drop chart/data routes left by earlier tests so this response wins.
  fetchMock.removeRoutes();
  fetchMock.post(
    'glob:*/api/v1/chart/data',
    failWithStatus ?? {
      result: [{ data: rows, colnames: ['report_date'], coltypes: [1] }],
    },
    { name: 'required-first-reset-chart-data' },
  );
  const filter = createFilter({
    id: requiredFirstResetId,
    filterType: 'filter_select',
    name: 'Report Date',
    chartsInScope: [onInactiveTab ? 19 : 18],
    targets: [{ datasetId: 7, column: { name: 'report_date' } }],
    controlValues: {
      enableEmptyFilter,
      defaultToFirstItem: true,
      multiSelect: false,
    },
    defaultDataMask: { filterState: {}, extraFormData: {} },
    requiredFirst: true,
  });
  const baseState = createStateWithFilter(
    filter,
    createDataMask(requiredFirstResetId, undefined, {}),
    { filterBarOrientation: FilterBarOrientation.Vertical },
  );
  const state = onInactiveTab
    ? {
        ...baseState,
        dashboardLayout: {
          present: tabbedLayoutWithInactiveChart,
          past: [],
          future: [],
        },
        dashboardState: {
          ...baseState.dashboardState,
          activeTabs: ['TAB-active'],
        },
      }
    : baseState;
  const store: Store = createStore(state, reducerIndex);
  const appliedValue = () =>
    (store.getState() as unknown as Pick<RootState, 'dataMask'>).dataMask[
      requiredFirstResetId
    ]?.filterState?.value;

  renderFilterBar(createOpenedBarProps(), undefined, store);
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });

  const resetAppliedValue = async () => {
    act(() => {
      store.dispatch(
        dataMaskActions.updateDataMask(requiredFirstResetId, {
          filterState: { value: undefined },
          extraFormData: {},
        }),
      );
    });
    await act(async () => {
      jest.advanceTimersByTime(1000);
    });
  };

  return { appliedValue, resetAppliedValue, store };
}

test.each([
  ['Retry', false],
  ['Retry', true],
  ['dashboard refresh', false],
  ['dashboard refresh', true],
])(
  'picks the first value of a requiredFirst filter after a successful %s (required: %s)',
  async (reload, required) => {
    const { appliedValue, store } = await renderRequiredFirstFilter({
      failWithStatus: 403,
      enableEmptyFilter: required,
    });
    const retry = await screen.findByRole('button', { name: 'Retry filter' });
    expect(appliedValue()).toBeNull();

    fetchMock.removeRoute('required-first-reset-chart-data');
    fetchMock.post(
      'glob:*/api/v1/chart/data',
      {
        result: [
          {
            data: [{ report_date: '2026-12-08' }],
            colnames: ['report_date'],
            coltypes: [1],
          },
        ],
      },
      { name: 'required-first-reset-chart-data' },
    );
    if (reload === 'Retry') {
      await userEvent.click(retry, { delay: null });
    } else {
      act(() => {
        store.dispatch(onFiltersRefresh(false));
      });
    }
    await act(async () => {
      jest.advanceTimersByTime(1000);
    });

    // A required filter only stages its value until Apply is clicked.
    if (required) {
      expect(appliedValue()).toBeNull();
      await userEvent.click(screen.getByTestId(getTestId('apply-button')), {
        delay: null,
      });
    }
    await waitFor(() => expect(appliedValue()).toEqual(['2026-12-08']));
    fetchMock.removeRoute('required-first-reset-chart-data');
  },
);

test('re-applies the first value of a requiredFirst filter after its applied value is reset', async () => {
  // A requiredFirst filter must select and apply its first value again after
  // a reset, otherwise the dashboard stays blocked on "Unable to load
  // dashboard".
  const { appliedValue, resetAppliedValue } = await renderRequiredFirstFilter();
  await waitFor(() => expect(appliedValue()).toEqual(['2026-12-08']));

  await resetAppliedValue();

  await waitFor(() => expect(appliedValue()).toEqual(['2026-12-08']));
  fetchMock.removeRoute('required-first-reset-chart-data');
});

test('re-applies the first value of a requiredFirst filter scoped to an inactive tab after a reset', async () => {
  // Out of scope, the filter carries no validation status, so the mask it
  // rebuilds after the reset is identical to the one it published before.
  const { appliedValue, resetAppliedValue } = await renderRequiredFirstFilter({
    onInactiveTab: true,
  });
  await waitFor(() => expect(appliedValue()).toEqual(['2026-12-08']));

  await resetAppliedValue();

  await waitFor(() => expect(appliedValue()).toEqual(['2026-12-08']));
  fetchMock.removeRoute('required-first-reset-chart-data');
});

test('re-applies null for a requiredFirst filter without options after a reset', async () => {
  // With no options the filter settles on null, which unblocks the dashboard;
  // after a reset it rebuilds the same null and must publish it again.
  const { appliedValue, resetAppliedValue } = await renderRequiredFirstFilter({
    rows: [],
  });
  await waitFor(() => expect(appliedValue()).toBeNull());

  await resetAppliedValue();

  await waitFor(() => expect(appliedValue()).toBeNull());
  fetchMock.removeRoute('required-first-reset-chart-data');
});

test('applies null for a requiredFirst filter whose options fail to load', async () => {
  // The dashboard waits for this filter's applied value, so a failed query must
  // still settle it.
  const { appliedValue } = await renderRequiredFirstFilter({
    failWithStatus: 403,
  });

  await waitFor(() => expect(appliedValue()).toBeNull());
  expect(
    screen.getByRole('button', { name: 'Retry filter' }),
  ).toBeInTheDocument();
  fetchMock.removeRoute('required-first-reset-chart-data');
});

test('re-applies the first value of a requiredFirst filter cleared without applying and then reset', async () => {
  const { appliedValue, resetAppliedValue } = await renderRequiredFirstFilter();
  await waitFor(() => expect(appliedValue()).toEqual(['2026-12-08']));

  const filterLabel = await screen.findByText('Report Date');
  const filterFormItem = filterLabel.closest('.ant-form-item') as HTMLElement;
  const clearIcon = filterFormItem.querySelector(
    '.ant-select-clear',
  ) as HTMLElement;
  await act(async () => {
    await userEvent.click(clearIcon);
  });
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  // The clear is only staged; the applied value is unchanged.
  expect(appliedValue()).toEqual(['2026-12-08']);

  await resetAppliedValue();

  await waitFor(() => expect(appliedValue()).toEqual(['2026-12-08']));
  fetchMock.removeRoute('required-first-reset-chart-data');
});

test.each([true, false])(
  'a cascade-cleared requiredFirst child (required: %s) never takes the previous parent first option',
  async (required: boolean) => {
    const childFirstId = 'NATIVE_FILTER-cascade-required-first';
    const childFirst = createFilter({
      id: childFirstId,
      name: 'First City',
      filterType: 'filter_select',
      targets: [{ datasetId: 7, column: { name: 'city' } }],
      cascadeParentIds: [parentId],
      controlValues: { defaultToFirstItem: true, enableEmptyFilter: required },
      requiredFirst: true,
      chartsInScope: [18],
    });

    // City options for the UK are held back until released, so the child is
    // inspected while it still only has the USA options on hand.
    let releaseUkCities: () => void = () => {};
    const ukCities = new Promise<void>(resolve => {
      releaseUkCities = resolve;
    });
    const cityResponse = (city: string) => ({
      result: [
        {
          data: [{ city }],
          colnames: ['city'],
          coltypes: [1],
          applied_filters: [],
        },
      ],
    });
    fetchMock.removeRoutes();
    fetchMock.post('glob:*/api/v1/chart/data', async ({ options }) => {
      const body = String(options.body);
      if (!body.includes('"city"')) {
        return {
          result: [
            {
              data: [{ country: 'USA' }, { country: 'UK' }],
              colnames: ['country'],
              coltypes: [1],
              applied_filters: [],
            },
          ],
        };
      }
      if (body.includes('"UK"')) {
        await ukCities;
        return cityResponse('London');
      }
      return cityResponse('Champaign');
    });

    const baseState = createCascadeState();
    const state = {
      ...baseState,
      nativeFilters: {
        filters: {
          [parentId]: baseState.nativeFilters.filters[parentId],
          [childFirstId]: childFirst,
        },
        filtersState: {},
      },
      dashboardInfo: {
        ...baseState.dashboardInfo,
        metadata: {
          native_filter_configuration: [
            baseState.dashboardInfo.metadata.native_filter_configuration[0],
            childFirst,
          ],
          chart_configuration: {},
        },
      },
      dataMask: {
        [parentId]: createDataMask(parentId, ['USA'], {
          filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
        }),
        [childFirstId]: createDataMask(childFirstId, ['Champaign'], {
          filters: [{ col: 'city', op: 'IN', val: ['Champaign'] }],
        }),
      },
    };
    const store: Store = createStore(state, reducerIndex);
    const childValue = () =>
      (store.getState() as RootState).dataMask[childFirstId]?.filterState
        ?.value;
    renderFilterBar(createOpenedBarProps(), undefined, store);

    await act(async () => {
      jest.advanceTimersByTime(1000);
    });

    const parentLabel = await screen.findByText('Country');
    const parentFormItem = parentLabel.closest('.ant-form-item') as HTMLElement;
    await act(async () => {
      await userEvent.click(within(parentFormItem).getByRole('combobox'));
    });
    const ukOption = await screen.findByText('UK');
    await act(async () => {
      await userEvent.click(ukOption);
    });
    await act(async () => {
      jest.advanceTimersByTime(1000);
    });

    // The child is cleared, not re-seeded from the USA options still on hand.
    const childFormItem = screen
      .getByText('First City')
      .closest('.ant-form-item') as HTMLElement;
    expect(
      within(childFormItem).queryByText('Champaign'),
    ).not.toBeInTheDocument();
    const applyButton = screen.getByTestId(getTestId('apply-button'));
    if (required) {
      expect(applyButton).toBeDisabled();
    } else {
      // Applying before the UK options load commits the cleared value.
      await act(async () => {
        await userEvent.click(applyButton);
      });
      expect(childValue()).toBeUndefined();
    }

    const appliedValues: unknown[] = [];
    const unsubscribe = store.subscribe(() => {
      appliedValues.push(childValue());
    });
    await act(async () => {
      releaseUkCities();
      jest.advanceTimersByTime(1000);
    });
    if (required) {
      await waitFor(() =>
        expect(screen.getByTestId(getTestId('apply-button'))).toBeEnabled(),
      );
      await act(async () => {
        await userEvent.click(screen.getByTestId(getTestId('apply-button')));
      });
    }

    await waitFor(() => expect(childValue()).toEqual(['London']));
    unsubscribe();
    if (!required) {
      expect(appliedValues).not.toContainEqual(['Champaign']);
    }
  },
);

test('Restore default values puts a requiredFirst filter back on its first value', async () => {
  // The saved default of a "Select first filter value by default" filter has
  // no value, so the first option is what there is to restore.
  const { appliedValue } = await renderRequiredFirstFilter();
  await waitFor(() => expect(appliedValue()).toEqual(['2026-12-08']));
  // Queried each time: the button is remounted when its tooltip changes.
  const apply = () => screen.getByTestId(getTestId('apply-button'));

  await userEvent.click(screen.getByRole('combobox'));
  await userEvent.click(
    await screen.findByRole('option', { name: '2026-12-07' }),
  );
  await waitFor(() => expect(apply()).toBeEnabled());
  await userEvent.click(apply());
  await waitFor(() => expect(appliedValue()).toEqual(['2026-12-07']));

  await userEvent.click(screen.getByTestId('filterbar-orientation-icon'));
  await userEvent.click(
    screen.getByRole('menuitem', { name: 'Restore default values' }),
  );
  await act(async () => {
    jest.advanceTimersByTime(1000);
  });
  await waitFor(() => expect(apply()).toBeEnabled());
  expect(appliedValue()).toEqual(['2026-12-07']);

  await userEvent.click(apply());
  await waitFor(() => expect(appliedValue()).toEqual(['2026-12-08']));
  fetchMock.removeRoute('required-first-reset-chart-data');
});

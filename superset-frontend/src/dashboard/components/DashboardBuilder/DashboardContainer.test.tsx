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
import { StrictMode, useState } from 'react';
import {
  act,
  render,
  screen,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import type { LayoutItem } from 'src/dashboard/types';
import fetchMock from 'fetch-mock';
import { storeWithState } from 'spec/fixtures/mockStore';
import mockState from 'spec/fixtures/mockState';
import { sliceId } from 'spec/fixtures/mockChartQueries';
import {
  SupersetClient,
  ChartCustomizationType,
  NativeFilterType,
  CategoricalColorNamespace,
} from '@superset-ui/core';
import DashboardGrid from 'src/dashboard/containers/DashboardGrid';
import { ChartCustomizationPlugins } from 'src/constants';
import {
  applyDashboardLabelsColorOnLoad,
  persistDashboardLabelsColor,
  setEditMode,
  setUnsavedChanges,
  saveDashboardFinished,
} from 'src/dashboard/actions/dashboardState';
import { dashboardInfoChanged } from 'src/dashboard/actions/dashboardInfo';
import {
  openVersionHistoryPanel,
  setVersionPreview,
  clearVersionPreview,
} from 'src/features/versionHistory/reducer';
import { HYDRATE_DASHBOARD } from 'src/dashboard/actions/hydrate';
import getFormDataWithExtraFilters from 'src/dashboard/util/charts/getFormDataWithExtraFilters';
import { CHART_TYPE } from '../../util/componentTypes';
import DashboardContainer, {
  hasActiveFiltersSelector,
} from './DashboardContainer';
import * as nativeFiltersActions from '../../actions/nativeFilters';
import * as chartCustomizationActions from '../../actions/chartCustomizationActions';

fetchMock.get('glob:*/csstemplateasyncmodelview/api/read', {});
fetchMock.put('glob:*/api/v1/dashboard/*/colors*', {});
fetchMock.post('glob:*/log/?*', {});

jest.mock('@visx/responsive', () => ({
  useParentSize: () => ({ parentRef: { current: null }, width: 800 }),
}));

jest.mock('src/dashboard/containers/DashboardGrid', () => ({
  __esModule: true,
  default: jest.fn(() => <div data-test="mock-dashboard-grid" />),
}));

// DashboardContainer dispatches these on mount, so unit tests stub them.
jest.mock('src/dashboard/actions/dashboardState', () => ({
  ...jest.requireActual('src/dashboard/actions/dashboardState'),
  applyDashboardLabelsColorOnLoad: jest.fn(() => () => undefined),
  updateDashboardLabelsColor: jest.fn(() => () => undefined),
  persistDashboardLabelsColor: jest.fn(() => async () => undefined),
  ensureSyncedSharedLabelsColors: jest.fn(() => () => undefined),
  ensureSyncedLabelsColorMap: jest.fn(() => () => undefined),
}));

const defaultTestFilter = {
  id: 'FILTER-1',
  name: 'Test Filter',
  filterType: 'filter_select',
  targets: [
    {
      datasetId: 1,
      column: { name: 'country' },
    },
  ],
  defaultDataMask: {
    filterState: { value: null },
  },
  cascadeParentIds: [],
  scope: {
    rootPath: ['ROOT_ID'],
    excluded: [],
  },
  controlValues: {},
  type: NativeFilterType.NativeFilter,
};

function createTestState(overrides: Record<string, unknown> = {}) {
  const nativeFilterConfig = (
    overrides.dashboardInfo as
      | { metadata?: { native_filter_configuration?: unknown[] } }
      | undefined
  )?.metadata?.native_filter_configuration ?? [defaultTestFilter];

  const nativeFiltersMap: Record<string, unknown> = {};
  (nativeFilterConfig as Array<{ id: string }>).forEach(filter => {
    nativeFiltersMap[filter.id] = filter;
  });

  return {
    ...mockState,
    dashboardState: {
      ...mockState.dashboardState,
      sliceIds: [sliceId],
    },
    dashboardLayout: {
      ...mockState.dashboardLayout,
      present: {
        ...mockState.dashboardLayout.present,
        CHART_ID: {
          id: 'CHART_ID',
          type: CHART_TYPE,
          meta: {
            chartId: sliceId,
            width: 4,
            height: 10,
          },
          parents: ['ROOT_ID', 'GRID_ID', 'ROW_ID'],
        },
      },
    },
    dashboardInfo: {
      ...mockState.dashboardInfo,
      metadata: {
        ...mockState.dashboardInfo.metadata,
        native_filter_configuration: nativeFilterConfig,
      },
    },
    nativeFilters: {
      filters: nativeFiltersMap,
    },
    ...overrides,
  };
}

function setup(overrideState = {}) {
  const initialState = createTestState(overrideState);
  return render(<DashboardContainer />, {
    useRedux: true,
    store: storeWithState(initialState),
  });
}

test.each([
  {
    directPathToChild: [],
    activeTabs: ['TAB-second', 'TAB-nested-second'],
    expectedTab: 'TAB-second',
  },
  {
    directPathToChild: ['ROOT_ID', 'TABS-root', 'TAB-first'],
    activeTabs: ['TAB-second'],
    expectedTab: 'TAB-first',
  },
  {
    directPathToChild: [],
    activeTabs: ['TAB-deleted'],
    expectedTab: 'TAB-first',
  },
])(
  'renders $expectedTab with active tabs $activeTabs and path $directPathToChild',
  ({ directPathToChild, activeTabs, expectedTab }) => {
    jest
      .mocked(DashboardGrid)
      .mockImplementation(({ gridComponent }) => (
        <div data-test="mock-dashboard-grid">{gridComponent?.id}</div>
      ));
    const topLevelTabs: LayoutItem = {
      id: 'TABS-root',
      type: 'TABS',
      parents: ['ROOT_ID'],
      children: ['TAB-first', 'TAB-second'],
      meta: {},
    };
    const initialState = createTestState({
      dashboardState: {
        ...mockState.dashboardState,
        directPathToChild,
        activeTabs,
      },
      dashboardLayout: {
        ...mockState.dashboardLayout,
        present: {
          ROOT_ID: {
            id: 'ROOT_ID',
            type: 'ROOT',
            children: [topLevelTabs.id],
          },
          [topLevelTabs.id]: topLevelTabs,
          ...Object.fromEntries(
            topLevelTabs.children.map(id => [
              id,
              {
                id,
                type: 'TAB',
                children: [],
                parents: ['ROOT_ID', topLevelTabs.id],
                meta: {},
              },
            ]),
          ),
        },
      },
    });

    render(<DashboardContainer topLevelTabs={topLevelTabs} />, {
      store: storeWithState(initialState),
    });

    expect(
      within(screen.getByRole('tabpanel')).getByText(expectedTab),
    ).toBeInTheDocument();
  },
);

function setupWithStore(overrideState = {}) {
  const initialState = createTestState(overrideState);
  const store = storeWithState(initialState);
  const renderResult = render(<DashboardContainer />, {
    useRedux: true,
    store,
  });
  return { store, ...renderResult };
}

let setInScopeStatusMock: jest.SpyInstance;
const originalSetInScopeStatus = nativeFiltersActions.setInScopeStatusOfFilters;

beforeEach(() => {
  setInScopeStatusMock = jest.spyOn(
    nativeFiltersActions,
    'setInScopeStatusOfFilters',
  );
  setInScopeStatusMock.mockImplementation(args => {
    const thunk = originalSetInScopeStatus(args);
    return thunk;
  });
});

afterEach(() => {
  setInScopeStatusMock.mockRestore();
  jest
    .mocked(applyDashboardLabelsColorOnLoad)
    .mockImplementation(() => async () => {});
  jest
    .mocked(DashboardGrid)
    .mockImplementation(() => <div data-test="mock-dashboard-grid" />);
});

test('calculates chartsInScope correctly for filters', async () => {
  setup();

  await waitFor(() => {
    expect(setInScopeStatusMock).toHaveBeenCalled();
  });

  expect(setInScopeStatusMock).toHaveBeenCalledWith(
    expect.arrayContaining([
      expect.objectContaining({
        filterId: 'FILTER-1',
        chartsInScope: [sliceId],
      }),
    ]),
  );
});

test('preserves chartsInScope when filter non-scope properties change', async () => {
  const { store } = setupWithStore();

  await waitFor(() => {
    expect(setInScopeStatusMock).toHaveBeenCalled();
  });

  const stateBeforeUpdate = store.getState();
  const filterBeforeUpdate =
    stateBeforeUpdate.nativeFilters.filters['FILTER-1'];

  expect(filterBeforeUpdate.chartsInScope).toEqual([sliceId]);

  store.dispatch({
    type: 'SET_NATIVE_FILTERS_CONFIG_COMPLETE',
    filterChanges: [
      {
        ...filterBeforeUpdate,
        controlValues: {
          ...filterBeforeUpdate.controlValues,
          sortAscending: false,
        },
      },
    ],
  });

  const stateAfterUpdate = store.getState();
  const filterAfterUpdate = stateAfterUpdate.nativeFilters.filters['FILTER-1'];

  expect(filterAfterUpdate.chartsInScope).toEqual([sliceId]);
  expect(filterAfterUpdate.controlValues?.sortAscending).toBe(false);
});

test('handles multiple filters with different scopes', async () => {
  const baseDashboardLayout = mockState.dashboardLayout.present;
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const { CHART_ID: _removed, ...cleanLayout } = baseDashboardLayout;

  const multipleFilters = [
    {
      id: 'FILTER-1',
      name: 'Filter 1',
      filterType: 'filter_select',
      targets: [{ datasetId: 1, column: { name: 'country' } }],
      scope: { rootPath: ['ROOT_ID'], excluded: [] },
      controlValues: {},
      type: NativeFilterType.NativeFilter,
    },
    {
      id: 'FILTER-2',
      name: 'Filter 2',
      filterType: 'filter_select',
      targets: [{ datasetId: 1, column: { name: 'region' } }],
      scope: { rootPath: ['ROOT_ID'], excluded: [19] },
      controlValues: {},
      type: NativeFilterType.NativeFilter,
    },
  ];

  const stateWithMultipleFilters = {
    dashboardState: {
      ...mockState.dashboardState,
      sliceIds: [18, 19],
    },
    dashboardLayout: {
      ...mockState.dashboardLayout,
      present: {
        ...cleanLayout,
        CHART_ID_1: {
          id: 'CHART_ID_1',
          type: CHART_TYPE,
          meta: { chartId: 18, width: 4, height: 10 },
          parents: ['ROOT_ID', 'GRID_ID', 'ROW_ID'],
        },
        CHART_ID_2: {
          id: 'CHART_ID_2',
          type: CHART_TYPE,
          meta: { chartId: 19, width: 4, height: 10 },
          parents: ['ROOT_ID', 'GRID_ID', 'ROW_ID'],
        },
      },
    },
    dashboardInfo: {
      ...mockState.dashboardInfo,
      metadata: {
        ...mockState.dashboardInfo.metadata,
        native_filter_configuration: multipleFilters,
      },
    },
    nativeFilters: {
      filters: {
        'FILTER-1': multipleFilters[0],
        'FILTER-2': multipleFilters[1],
      },
    },
  };

  setup(stateWithMultipleFilters);

  await waitFor(() => {
    expect(setInScopeStatusMock).toHaveBeenCalled();
  });

  expect(setInScopeStatusMock).toHaveBeenCalledWith(
    expect.arrayContaining([
      expect.objectContaining({
        filterId: 'FILTER-1',
        chartsInScope: expect.arrayContaining([18, 19]),
      }),
      expect.objectContaining({
        filterId: 'FILTER-2',
        chartsInScope: [18],
      }),
    ]),
  );
});

test('handles filters with no charts in scope', async () => {
  const stateWithExcludedFilter = createTestState({
    dashboardInfo: {
      ...mockState.dashboardInfo,
      metadata: {
        ...mockState.dashboardInfo.metadata,
        native_filter_configuration: [
          {
            id: 'FILTER-1',
            name: 'Excluded Filter',
            filterType: 'filter_select',
            targets: [{ datasetId: 1, column: { name: 'country' } }],
            scope: {
              rootPath: ['ROOT_ID'],
              excluded: [sliceId],
            },
            controlValues: {},
            type: NativeFilterType.NativeFilter,
          },
        ],
      },
    },
  });

  setup(stateWithExcludedFilter);

  await waitFor(() => {
    expect(setInScopeStatusMock).toHaveBeenCalled();
  });

  expect(setInScopeStatusMock).toHaveBeenCalledWith(
    expect.arrayContaining([
      expect.objectContaining({
        filterId: 'FILTER-1',
        chartsInScope: [],
      }),
    ]),
  );
});

test('keeps the last scope for a duplicate filter id without redispatching', async () => {
  const lastFilter = {
    ...defaultTestFilter,
    scope: { rootPath: ['ROOT_ID'], excluded: [sliceId] },
  };
  // Bound a regression so the test fails without entering an update loop.
  setInScopeStatusMock.mockImplementation(args =>
    setInScopeStatusMock.mock.calls.length <= 3
      ? originalSetInScopeStatus(args)
      : () => undefined,
  );
  const { store } = setupWithStore({
    dashboardInfo: {
      ...mockState.dashboardInfo,
      metadata: {
        ...mockState.dashboardInfo.metadata,
        native_filter_configuration: [defaultTestFilter, lastFilter],
      },
    },
  });

  await waitFor(() => {
    expect(store.getState().nativeFilters.filters[lastFilter.id]).toMatchObject(
      {
        chartsInScope: [],
        tabsInScope: [],
      },
    );
  });
  expect(setInScopeStatusMock).toHaveBeenCalledTimes(1);
});

test.each([false, true])(
  'stabilizes scopes when a filter and customization share an id (stored customization: %s)',
  async storedAsCustomization => {
    const filter = defaultTestFilter;
    const customization = {
      ...filter,
      type: ChartCustomizationType.ChartCustomization,
      filterType: ChartCustomizationPlugins.TimeGrain,
      defaultDataMask: {},
      scope: { rootPath: ['ROOT_ID'], excluded: [sliceId] },
    };
    const original = chartCustomizationActions.setInScopeStatusOfCustomizations;
    const customizationSpy = jest.spyOn(
      chartCustomizationActions,
      'setInScopeStatusOfCustomizations',
    );
    // Bound both writers so a regression fails without entering an update loop.
    setInScopeStatusMock.mockImplementation(args =>
      setInScopeStatusMock.mock.calls.length <= 3
        ? originalSetInScopeStatus(args)
        : () => undefined,
    );
    customizationSpy.mockImplementation(args =>
      customizationSpy.mock.calls.length <= 3
        ? original(args)
        : () => undefined,
    );
    try {
      const { store, rerender } = setupWithStore({
        dashboardInfo: {
          ...mockState.dashboardInfo,
          metadata: {
            ...mockState.dashboardInfo.metadata,
            native_filter_configuration: [filter],
            chart_customization_config: [customization],
          },
        },
        nativeFilters: {
          filters: {
            [filter.id]: storedAsCustomization ? customization : filter,
          },
        },
      });
      await waitFor(() => {
        expect(store.getState().nativeFilters.filters[filter.id]).toMatchObject(
          {
            type: storedAsCustomization
              ? ChartCustomizationType.ChartCustomization
              : NativeFilterType.NativeFilter,
            chartsInScope: storedAsCustomization ? [] : [sliceId],
            tabsInScope: [],
          },
        );
      });
      expect(setInScopeStatusMock).toHaveBeenCalledTimes(
        storedAsCustomization ? 1 : 2,
      );
      expect(customizationSpy).toHaveBeenCalledTimes(1);

      setInScopeStatusMock.mockClear();
      customizationSpy.mockClear();
      rerender(<DashboardContainer />);
      expect(setInScopeStatusMock).not.toHaveBeenCalled();
      expect(customizationSpy).not.toHaveBeenCalled();
    } finally {
      customizationSpy.mockRestore();
    }
  },
);

test.each([
  { chartsInScope: [999], tabsInScope: ['TAB-STALE'] },
  { chartsInScope: [sliceId], tabsInScope: ['TAB-STALE'] },
])(
  'repairs hydrated filter scopes %j before building chart queries',
  async staleScopes => {
    const otherChartId = sliceId + 1;
    const filter = {
      ...defaultTestFilter,
      scope: { rootPath: ['TAB-A'], excluded: [] },
    };
    const selectedMask = {
      id: filter.id,
      filterState: { value: ['UK'] },
      extraFormData: {
        filters: [{ col: 'country', op: 'IN' as const, val: ['UK'] }],
      },
    };
    const { store } = setupWithStore({
      dashboardState: {
        ...mockState.dashboardState,
        sliceIds: [sliceId, otherChartId],
      },
      dashboardLayout: {
        ...mockState.dashboardLayout,
        present: {
          ROOT_ID: { id: 'ROOT_ID', type: 'ROOT', children: ['TABS-1'] },
          GRID_ID: { id: 'GRID_ID', type: 'GRID', children: [] },
          'TABS-1': {
            id: 'TABS-1',
            type: 'TABS',
            children: ['TAB-A', 'TAB-B'],
            parents: ['ROOT_ID'],
          },
          'TAB-A': {
            id: 'TAB-A',
            type: 'TAB',
            children: ['CHART-A'],
            parents: ['ROOT_ID', 'TABS-1'],
          },
          'TAB-B': {
            id: 'TAB-B',
            type: 'TAB',
            children: ['CHART-B'],
            parents: ['ROOT_ID', 'TABS-1'],
          },
          'CHART-A': {
            id: 'CHART-A',
            type: CHART_TYPE,
            meta: { chartId: sliceId },
            parents: ['ROOT_ID', 'TABS-1', 'TAB-A'],
          },
          'CHART-B': {
            id: 'CHART-B',
            type: CHART_TYPE,
            meta: { chartId: otherChartId },
            parents: ['ROOT_ID', 'TABS-1', 'TAB-B'],
          },
        },
      },
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          native_filter_configuration: [filter],
        },
      },
      nativeFilters: { filters: { [filter.id]: filter } },
      dataMask: { [filter.id]: selectedMask },
    });

    await waitFor(() => {
      expect(store.getState().nativeFilters.filters[filter.id]).toMatchObject({
        chartsInScope: [sliceId],
        tabsInScope: ['TAB-A'],
      });
    });
    const hydratedState = store.getState();
    setInScopeStatusMock.mockClear();

    act(() => {
      store.dispatch({
        type: HYDRATE_DASHBOARD,
        data: {
          ...hydratedState,
          dashboardInfo: {
            ...hydratedState.dashboardInfo,
            metadata: {
              ...hydratedState.dashboardInfo.metadata,
              native_filter_configuration: [{ ...filter, ...staleScopes }],
            },
          },
          nativeFilters: {
            filters: { [filter.id]: { ...filter, ...staleScopes } },
          },
        },
      });
    });

    await waitFor(() => {
      expect(store.getState().nativeFilters.filters[filter.id]).toMatchObject({
        chartsInScope: [sliceId],
        tabsInScope: ['TAB-A'],
      });
    });
    const state = store.getState();
    expect(state.dataMask[filter.id]).toMatchObject(selectedMask);
    const queryArgs = {
      chartConfiguration: {},
      filters: {},
      nativeFilters: state.nativeFilters.filters,
      dataMask: state.dataMask,
      extraControls: {},
      allSliceIds: [sliceId, otherChartId],
    };
    expect(
      getFormDataWithExtraFilters({
        ...queryArgs,
        chart: state.charts[sliceId],
        sliceId,
      }).extra_form_data,
    ).toEqual(selectedMask.extraFormData);
    expect(
      getFormDataWithExtraFilters({
        ...queryArgs,
        chart: { ...state.charts[sliceId], id: otherChartId },
        sliceId: otherChartId,
      }).extra_form_data,
    ).toBeUndefined();
    expect(setInScopeStatusMock).toHaveBeenCalledTimes(1);
  },
);

test('recomputes filter scope when its only chart is removed', async () => {
  const { CHART_ID: _removedChart, ...layoutWithoutChart } =
    mockState.dashboardLayout.present;
  const stateWithoutChart = createTestState({
    dashboardState: {
      ...mockState.dashboardState,
      sliceIds: [],
    },
    dashboardLayout: {
      ...mockState.dashboardLayout,
      present: layoutWithoutChart,
    },
  });

  setup(stateWithoutChart);

  await waitFor(() => {
    expect(setInScopeStatusMock).toHaveBeenCalledWith(
      expect.arrayContaining([
        expect.objectContaining({
          filterId: 'FILTER-1',
          chartsInScope: [],
        }),
      ]),
    );
  });
});

test('does not dispatch when there are no filters', () => {
  const stateWithoutFilters = createTestState({
    dashboardInfo: {
      ...mockState.dashboardInfo,
      metadata: {
        ...mockState.dashboardInfo.metadata,
        native_filter_configuration: [],
      },
    },
  });

  setup(stateWithoutFilters);

  expect(setInScopeStatusMock).not.toHaveBeenCalled();
});

test('calculates tabsInScope for filters with tab-scoped charts', async () => {
  const baseDashboardLayout = mockState.dashboardLayout.present;
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const { CHART_ID: _removed, ...cleanLayout } = baseDashboardLayout;

  const tabScopedFilter = {
    id: 'FILTER-TAB-SCOPED',
    name: 'Tab Scoped Filter',
    filterType: 'filter_select',
    targets: [{ datasetId: 1, column: { name: 'region' } }],
    scope: { rootPath: ['ROOT_ID'], excluded: [22] },
    controlValues: {},
    type: NativeFilterType.NativeFilter,
  };

  const stateWithTabs = {
    dashboardState: {
      ...mockState.dashboardState,
      sliceIds: [20, 21, 22],
    },
    dashboardLayout: {
      ...mockState.dashboardLayout,
      present: {
        ...cleanLayout,
        ROOT_ID: {
          id: 'ROOT_ID',
          type: 'ROOT',
          children: ['TABS-1'],
        },
        'TABS-1': {
          id: 'TABS-1',
          type: 'TABS',
          children: ['TAB-A', 'TAB-B'],
          parents: ['ROOT_ID'],
        },
        'TAB-A': {
          id: 'TAB-A',
          type: 'TAB',
          children: ['CHART-A1', 'CHART-A2'],
          parents: ['ROOT_ID', 'TABS-1'],
          meta: { text: 'Tab A' },
        },
        'TAB-B': {
          id: 'TAB-B',
          type: 'TAB',
          children: ['CHART-B1'],
          parents: ['ROOT_ID', 'TABS-1'],
          meta: { text: 'Tab B' },
        },
        'CHART-A1': {
          id: 'CHART-A1',
          type: CHART_TYPE,
          meta: { chartId: 20, width: 4, height: 10 },
          parents: ['ROOT_ID', 'TABS-1', 'TAB-A'],
        },
        'CHART-A2': {
          id: 'CHART-A2',
          type: CHART_TYPE,
          meta: { chartId: 21, width: 4, height: 10 },
          parents: ['ROOT_ID', 'TABS-1', 'TAB-A'],
        },
        'CHART-B1': {
          id: 'CHART-B1',
          type: CHART_TYPE,
          meta: { chartId: 22, width: 4, height: 10 },
          parents: ['ROOT_ID', 'TABS-1', 'TAB-B'],
        },
      },
    },
    dashboardInfo: {
      ...mockState.dashboardInfo,
      metadata: {
        ...mockState.dashboardInfo.metadata,
        native_filter_configuration: [tabScopedFilter],
      },
    },
    nativeFilters: {
      filters: {
        'FILTER-TAB-SCOPED': tabScopedFilter,
      },
    },
  };

  setup(stateWithTabs);

  await waitFor(() => {
    expect(setInScopeStatusMock).toHaveBeenCalled();
  });

  expect(setInScopeStatusMock).toHaveBeenCalledWith(
    expect.arrayContaining([
      expect.objectContaining({
        filterId: 'FILTER-TAB-SCOPED',
        chartsInScope: expect.arrayContaining([20, 21]),
        tabsInScope: expect.arrayContaining(['TAB-A']),
      }),
    ]),
  );
});

// Chart customization scope tests.

test('keeps the last scope for a duplicate customization id without redispatching', async () => {
  const customization = {
    ...defaultTestFilter,
    id: 'CHART_CUSTOMIZATION-duplicate',
    type: ChartCustomizationType.ChartCustomization,
    filterType: ChartCustomizationPlugins.TimeGrain,
    defaultDataMask: {},
  };
  const lastCustomization = {
    ...customization,
    scope: { rootPath: ['ROOT_ID'], excluded: [sliceId] },
  };
  const original = chartCustomizationActions.setInScopeStatusOfCustomizations;
  const spy = jest.spyOn(
    chartCustomizationActions,
    'setInScopeStatusOfCustomizations',
  );
  // Bound a regression so the test fails without entering an update loop.
  spy.mockImplementation(args =>
    spy.mock.calls.length <= 3 ? original(args) : () => undefined,
  );
  try {
    const { store } = setupWithStore({
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          native_filter_configuration: [],
          chart_customization_config: [customization, lastCustomization],
        },
      },
      nativeFilters: {
        filters: { [customization.id]: lastCustomization },
      },
    });
    await waitFor(() => {
      expect(
        store.getState().nativeFilters.filters[customization.id],
      ).toMatchObject({
        chartsInScope: [],
        tabsInScope: [],
      });
    });
    expect(spy).toHaveBeenCalledTimes(1);
  } finally {
    spy.mockRestore();
  }
});

test('calculates chartsInScope correctly for new-format chart customizations', async () => {
  const customizationId = 'CHART_CUSTOMIZATION-1';
  const originalFn = chartCustomizationActions.setInScopeStatusOfCustomizations;
  const spy = jest.spyOn(
    chartCustomizationActions,
    'setInScopeStatusOfCustomizations',
  );
  spy.mockImplementation(args => originalFn(args));

  try {
    const state = {
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          native_filter_configuration: [],
          chart_customization_config: [
            {
              id: customizationId,
              type: 'CHART_CUSTOMIZATION',
              name: 'Dynamic Group By',
              filterType: 'chart_customization_dynamic_groupby',
              targets: [{ datasetId: 1, column: { name: 'status' } }],
              scope: { rootPath: ['ROOT_ID'], excluded: [] },
              chartsInScope: [],
              defaultDataMask: {},
              controlValues: {},
            },
          ],
        },
      },
      nativeFilters: {
        filters: {
          [customizationId]: {
            id: customizationId,
            type: 'CHART_CUSTOMIZATION',
            chartsInScope: [],
          },
        },
      },
    };
    setup(state);

    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith(
        expect.arrayContaining([
          expect.objectContaining({
            customizationId,
            chartsInScope: [sliceId],
          }),
        ]),
      );
    });
  } finally {
    spy.mockRestore();
  }
});

test.each([
  { chartsInScope: [999], tabsInScope: [] },
  { chartsInScope: [sliceId], tabsInScope: ['TAB-STALE'] },
])('repairs hydrated chart customization scopes %j', async staleScopes => {
  const customization = {
    ...defaultTestFilter,
    id: 'CHART_CUSTOMIZATION-time-grain',
    type: ChartCustomizationType.ChartCustomization,
    filterType: ChartCustomizationPlugins.TimeGrain,
    defaultDataMask: {},
  };
  const selectedMask = {
    id: customization.id,
    filterState: { value: 'P1Y' },
    extraFormData: { time_grain_sqla: 'P1Y' },
  };
  const spy = jest.spyOn(
    chartCustomizationActions,
    'setInScopeStatusOfCustomizations',
  );
  try {
    const { store } = setupWithStore({
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          native_filter_configuration: [],
          chart_customization_config: [customization],
        },
      },
      nativeFilters: { filters: { [customization.id]: customization } },
      dataMask: { [customization.id]: selectedMask },
    });
    await waitFor(() => {
      expect(
        store.getState().nativeFilters.filters[customization.id],
      ).toMatchObject({
        chartsInScope: [sliceId],
        tabsInScope: [],
      });
    });
    const hydratedState = store.getState();
    spy.mockClear();
    act(() => {
      store.dispatch({
        type: HYDRATE_DASHBOARD,
        data: {
          ...hydratedState,
          nativeFilters: {
            filters: {
              [customization.id]: { ...customization, ...staleScopes },
            },
          },
          dashboardInfo: {
            ...hydratedState.dashboardInfo,
            metadata: {
              ...hydratedState.dashboardInfo.metadata,
              chart_customization_config: [
                { ...customization, ...staleScopes },
              ],
            },
          },
        },
      });
    });
    await waitFor(() => {
      expect(
        store.getState().nativeFilters.filters[customization.id],
      ).toMatchObject({
        chartsInScope: [sliceId],
        tabsInScope: [],
      });
    });
    const state = store.getState();
    expect(state.dataMask[customization.id]).toMatchObject(selectedMask);
    expect(
      getFormDataWithExtraFilters({
        chartConfiguration: {},
        chartCustomizationItems:
          state.dashboardInfo.metadata.chart_customization_config,
        chart: state.charts[sliceId],
        sliceId,
        filters: {},
        nativeFilters: state.nativeFilters.filters,
        dataMask: state.dataMask,
        extraControls: {},
        allSliceIds: [sliceId],
      }),
    ).toEqual(expect.objectContaining(selectedMask.extraFormData));
    expect(spy).toHaveBeenCalledTimes(1);
  } finally {
    spy.mockRestore();
  }
});

test('migrates legacy-format customizations before scope calculation for scope-less items', async () => {
  const legacyCustomizationId = 'CHART_CUSTOMIZATION-legacy-1';
  const originalFn = chartCustomizationActions.setInScopeStatusOfCustomizations;
  const spy = jest.spyOn(
    chartCustomizationActions,
    'setInScopeStatusOfCustomizations',
  );
  spy.mockImplementation(args => originalFn(args));

  try {
    const state = {
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          native_filter_configuration: [],
          chart_customization_config: [
            {
              id: legacyCustomizationId,
              customization: {
                dataset: 1,
                column: 'status',
                filterType: 'chart_customization_dynamic_groupby',
                name: 'Legacy Group By',
              },
            },
          ],
        },
      },
      nativeFilters: {
        filters: {
          [legacyCustomizationId]: {
            id: legacyCustomizationId,
            chartsInScope: [],
          },
        },
      },
    };
    setup(state);

    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith(
        expect.arrayContaining([
          expect.objectContaining({
            customizationId: legacyCustomizationId,
            chartsInScope: [sliceId],
          }),
        ]),
      );
    });
  } finally {
    spy.mockRestore();
  }
});

test('preserves legacy chart-specific customizations during scope calculation', async () => {
  const legacyCustomizationId = 'CHART_CUSTOMIZATION-legacy-chart-1';
  const originalFn = chartCustomizationActions.setInScopeStatusOfCustomizations;
  const spy = jest.spyOn(
    chartCustomizationActions,
    'setInScopeStatusOfCustomizations',
  );
  spy.mockImplementation(args => originalFn(args));

  const baseDashboardLayout = mockState.dashboardLayout.present;
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const { CHART_ID: _removed, ...cleanLayout } = baseDashboardLayout;

  try {
    const state = {
      dashboardState: {
        ...mockState.dashboardState,
        sliceIds: [18, 19],
      },
      dashboardLayout: {
        ...mockState.dashboardLayout,
        present: {
          ...cleanLayout,
          CHART_ID_1: {
            id: 'CHART_ID_1',
            type: CHART_TYPE,
            meta: { chartId: 18, width: 4, height: 10 },
            parents: ['ROOT_ID', 'GRID_ID', 'ROW_ID'],
          },
          CHART_ID_2: {
            id: 'CHART_ID_2',
            type: CHART_TYPE,
            meta: { chartId: 19, width: 4, height: 10 },
            parents: ['ROOT_ID', 'GRID_ID', 'ROW_ID'],
          },
        },
      },
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          native_filter_configuration: [],
          chart_customization_config: [
            {
              id: legacyCustomizationId,
              chartId: 18,
              customization: {
                dataset: 1,
                column: 'status',
                filterType: 'chart_customization_dynamic_groupby',
                name: 'Legacy Chart Scoped Group By',
              },
            },
          ],
        },
      },
      nativeFilters: {
        filters: {
          [legacyCustomizationId]: {
            id: legacyCustomizationId,
            chartsInScope: [],
          },
        },
      },
    };
    setup(state);

    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith(
        expect.arrayContaining([
          expect.objectContaining({
            customizationId: legacyCustomizationId,
            chartsInScope: [18],
          }),
        ]),
      );
    });
  } finally {
    spy.mockRestore();
  }
});

test('returns empty scope data for chart customization dividers', async () => {
  const dividerId = 'CHART_CUSTOMIZATION_DIVIDER-1';
  const originalFn = chartCustomizationActions.setInScopeStatusOfCustomizations;
  const spy = jest.spyOn(
    chartCustomizationActions,
    'setInScopeStatusOfCustomizations',
  );
  spy.mockImplementation(args => originalFn(args));

  try {
    const state = {
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          native_filter_configuration: [],
          chart_customization_config: [
            {
              id: dividerId,
              type: ChartCustomizationType.Divider,
              title: 'Divider',
              description: 'Section divider',
            },
          ],
        },
      },
      nativeFilters: {
        filters: {
          [dividerId]: {
            id: dividerId,
            type: ChartCustomizationType.Divider,
          },
        },
      },
    };
    setup(state);

    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith(
        expect.arrayContaining([
          expect.objectContaining({
            customizationId: dividerId,
            chartsInScope: [],
            tabsInScope: [],
          }),
        ]),
      );
    });
  } finally {
    spy.mockRestore();
  }
});

test('does not crash when chart_customization_config contains a legacy item with customization: null', async () => {
  const nullCustomizationId = 'CHART_CUSTOMIZATION-null-1';
  const originalFn = chartCustomizationActions.setInScopeStatusOfCustomizations;
  const spy = jest.spyOn(
    chartCustomizationActions,
    'setInScopeStatusOfCustomizations',
  );
  spy.mockImplementation(args => originalFn(args));

  try {
    const state = {
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          native_filter_configuration: [],
          chart_customization_config: [
            {
              id: nullCustomizationId,
              customization: null,
            },
          ],
        },
      },
      nativeFilters: {
        filters: {
          [nullCustomizationId]: {
            id: nullCustomizationId,
            chartsInScope: [],
          },
        },
      },
    };

    setup(state);
    expect(screen.getByTestId('mock-dashboard-grid')).toBeInTheDocument();
  } finally {
    spy.mockRestore();
  }
});

test('does not crash when chart_customization_config contains a null entry', async () => {
  setup({
    dashboardInfo: {
      ...mockState.dashboardInfo,
      metadata: {
        ...mockState.dashboardInfo.metadata,
        native_filter_configuration: [],
        chart_customization_config: [null],
      },
    },
    nativeFilters: { filters: {} },
  });
  expect(screen.getByTestId('mock-dashboard-grid')).toBeInTheDocument();
});

test('does not crash when chart_customization_config contains an undefined entry', async () => {
  setup({
    dashboardInfo: {
      ...mockState.dashboardInfo,
      metadata: {
        ...mockState.dashboardInfo.metadata,
        native_filter_configuration: [],
        chart_customization_config: [undefined],
      },
    },
    nativeFilters: { filters: {} },
  });
  expect(screen.getByTestId('mock-dashboard-grid')).toBeInTheDocument();
});

test('does not crash when chart_customization_config mixes null and new-format items', async () => {
  const customizationId = 'CHART_CUSTOMIZATION-new-format-1';
  const originalFn = chartCustomizationActions.setInScopeStatusOfCustomizations;
  const spy = jest.spyOn(
    chartCustomizationActions,
    'setInScopeStatusOfCustomizations',
  );
  spy.mockImplementation(args => originalFn(args));

  try {
    setup({
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          native_filter_configuration: [],
          chart_customization_config: [
            null,
            {
              id: customizationId,
              type: 'CHART_CUSTOMIZATION',
              name: 'Dynamic Group By',
              filterType: 'chart_customization_dynamic_groupby',
              targets: [{ datasetId: 1, column: { name: 'status' } }],
              scope: { rootPath: ['ROOT_ID'], excluded: [] },
              chartsInScope: [],
              defaultDataMask: {},
              controlValues: {},
            },
          ],
        },
      },
      nativeFilters: {
        filters: {
          [customizationId]: {
            id: customizationId,
            type: 'CHART_CUSTOMIZATION',
            chartsInScope: [],
          },
        },
      },
    });
    expect(screen.getByTestId('mock-dashboard-grid')).toBeInTheDocument();

    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith(
        expect.arrayContaining([
          expect.objectContaining({
            customizationId,
            chartsInScope: [sliceId],
          }),
        ]),
      );
    });
  } finally {
    spy.mockRestore();
  }
});

test('does not dispatch setInScopeStatusOfCustomizations when chart_customization_config is empty', async () => {
  const spy = jest.spyOn(
    chartCustomizationActions,
    'setInScopeStatusOfCustomizations',
  );

  try {
    const state = {
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          native_filter_configuration: [],
          chart_customization_config: [],
        },
      },
      nativeFilters: { filters: {} },
    };
    setup(state);

    await waitFor(() => {
      expect(spy).not.toHaveBeenCalled();
    });
  } finally {
    spy.mockRestore();
  }
});

test.each([false, true])(
  'applies custom label colors before a cached chart consumes its first color scale (StrictMode=%s)',
  strict => {
    const namespace = 'initial-label-colors';
    CategoricalColorNamespace.getNamespace(namespace).resetColors();
    jest
      .mocked(applyDashboardLabelsColorOnLoad)
      .mockImplementation(
        jest.requireActual('src/dashboard/actions/dashboardState')
          .applyDashboardLabelsColorOnLoad,
      );
    jest.mocked(DashboardGrid).mockImplementation(function CachedChart() {
      const [color] = useState(() =>
        CategoricalColorNamespace.getScale(undefined, namespace).getColor(
          '20_Passed',
        ),
      );
      return <div data-test="cached-chart" data-color={color} />;
    });

    const initialState = createTestState({
      dashboardInfo: {
        ...mockState.dashboardInfo,
        metadata: {
          ...mockState.dashboardInfo.metadata,
          color_namespace: namespace,
          color_scheme: '',
          label_colors: { '20_Passed': '#008000' },
        },
      },
    });

    const { unmount } = render(
      strict ? (
        <StrictMode>
          <DashboardContainer />
        </StrictMode>
      ) : (
        <DashboardContainer />
      ),
      { useRedux: true, store: storeWithState(initialState) },
    );

    expect(screen.getByTestId('cached-chart')).toHaveAttribute(
      'data-color',
      '#008000',
    );
    unmount();
    CategoricalColorNamespace.getNamespace(namespace).resetColors();
  },
);

test.each([false, true])(
  'initializes the next dashboard colors before mounting its cached charts (new namespace=%s)',
  newNamespace => {
    const namespace = 'navigation-label-colors';
    let chartNamespace = namespace;
    CategoricalColorNamespace.getNamespace(namespace).resetColors();
    jest
      .mocked(applyDashboardLabelsColorOnLoad)
      .mockImplementation(
        jest.requireActual('src/dashboard/actions/dashboardState')
          .applyDashboardLabelsColorOnLoad,
      );
    jest.mocked(DashboardGrid).mockImplementation(function CachedChart() {
      const [color] = useState(() =>
        CategoricalColorNamespace.getScale(undefined, chartNamespace).getColor(
          '20_Passed',
        ),
      );
      return <div data-test="cached-chart" data-color={color} />;
    });
    const metadata = {
      ...mockState.dashboardInfo.metadata,
      color_namespace: namespace,
      color_scheme: '',
      label_colors: { '20_Passed': '#008000' },
    };
    const { store, unmount } = setupWithStore({
      dashboardInfo: { ...mockState.dashboardInfo, metadata },
    });
    expect(screen.getByTestId('cached-chart')).toHaveAttribute(
      'data-color',
      '#008000',
    );

    chartNamespace = newNamespace ? 'next-dashboard-colors' : namespace;
    act(() => {
      store.dispatch(
        dashboardInfoChanged({
          id: mockState.dashboardInfo.id + 1,
          metadata: {
            ...store.getState().dashboardInfo.metadata,
            ...metadata,
            color_namespace: chartNamespace,
            label_colors: { '20_Passed': '#ff0000' },
          },
        }),
      );
    });

    expect(screen.getByTestId('cached-chart')).toHaveAttribute(
      'data-color',
      '#ff0000',
    );
    unmount();
    CategoricalColorNamespace.getNamespace(namespace).resetColors();
    CategoricalColorNamespace.getNamespace(chartNamespace).resetColors();
  },
);

test('waits for dashboard hydration before mounting cached charts', () => {
  jest.mocked(applyDashboardLabelsColorOnLoad).mockClear();
  const { store } = setupWithStore({ dashboardInfo: {} });
  expect(screen.queryByTestId('mock-dashboard-grid')).not.toBeInTheDocument();
  expect(applyDashboardLabelsColorOnLoad).not.toHaveBeenCalled();

  act(() => {
    store.dispatch(dashboardInfoChanged({ id: mockState.dashboardInfo.id }));
  });

  expect(applyDashboardLabelsColorOnLoad).toHaveBeenCalled();
  expect(screen.getByTestId('mock-dashboard-grid')).toBeInTheDocument();
});

test('hasActiveFiltersSelector is false when no filter has a value', () => {
  expect(
    hasActiveFiltersSelector({
      dataMask: {
        'NATIVE_FILTER-1': { id: 'NATIVE_FILTER-1', filterState: {} },
        'NATIVE_FILTER-2': {
          id: 'NATIVE_FILTER-2',
          filterState: { value: [] },
        },
        'NATIVE_FILTER-3': {
          id: 'NATIVE_FILTER-3',
          filterState: { value: null },
        },
      },
    } as any),
  ).toBe(false);
});

test('hasActiveFiltersSelector is true when a native filter or cross-filter has a value', () => {
  expect(
    hasActiveFiltersSelector({
      dataMask: {
        'NATIVE_FILTER-1': {
          id: 'NATIVE_FILTER-1',
          filterState: { value: ['CA'] },
        },
      },
    } as any),
  ).toBe(true);
  expect(
    hasActiveFiltersSelector({
      dataMask: { 42: { id: 42, filterState: { value: ['Boys'] } } },
    } as any),
  ).toBe(true);
});

test('hasActiveFiltersSelector is true when filters are applied without a value', () => {
  // Unmatched ?f= URL filter: only extraFormData.filters is set
  expect(
    hasActiveFiltersSelector({
      dataMask: {
        'NATIVE_FILTER-1': {
          id: 'NATIVE_FILTER-1',
          filterState: {},
          extraFormData: {
            filters: [{ col: 'country', op: 'IN', val: ['CA'] }],
          },
        },
      },
    } as any),
  ).toBe(true);
  // Select filter with the empty-filter option and nothing selected
  expect(
    hasActiveFiltersSelector({
      dataMask: {
        'NATIVE_FILTER-1': {
          id: 'NATIVE_FILTER-1',
          filterState: { value: null },
          extraFormData: {
            adhoc_filters: [
              {
                expressionType: 'SQL',
                clause: 'WHERE',
                sqlExpression: '1 = 0',
              },
            ],
          },
        },
      },
    } as any),
  ).toBe(true);
  expect(
    hasActiveFiltersSelector({
      dataMask: {
        'NATIVE_FILTER-1': {
          id: 'NATIVE_FILTER-1',
          filterState: { value: null },
          extraFormData: { filters: [], adhoc_filters: [] },
        },
      },
    } as any),
  ).toBe(false);
});

test.each([
  { enabled: true, editor: true, expected: 1 },
  { enabled: true, editor: false, expected: 0 },
  { enabled: false, editor: true, expected: 0 },
])(
  'pending policy colors schedule $expected writes for editor=$editor with flag=$enabled',
  ({ enabled, editor, expected }) => {
    const flags = window.featureFlags;
    window.featureFlags = { ...flags, AUTO_REFRESH_POLICY: enabled };
    jest.useFakeTimers();
    jest.mocked(persistDashboardLabelsColor).mockClear();
    try {
      const { rerender } = setupWithStore({
        dashboardInfo: {
          ...mockState.dashboardInfo,
          dash_edit_perm: editor,
          metadata: {
            ...mockState.dashboardInfo.metadata,
            auto_refresh_policy: { auto_refresh_allowed: false },
          },
        },
        dashboardState: {
          ...mockState.dashboardState,
          labelsColorMapMustSync: true,
        },
      });
      act(() => {
        jest.advanceTimersByTime(2000);
      });
      rerender(<DashboardContainer />);
      act(() => {
        jest.advanceTimersByTime(30000);
      });
      expect(persistDashboardLabelsColor).toHaveBeenCalledTimes(expected);
    } finally {
      jest.useRealTimers();
      window.featureFlags = flags;
    }
  },
);

test('Apply cancels pending color sync through a refused save and discard', async () => {
  const flags = window.featureFlags;
  window.featureFlags = { ...flags, AUTO_REFRESH_POLICY: true };
  jest.useFakeTimers();
  const persist = jest.mocked(persistDashboardLabelsColor);
  persist.mockImplementation(
    jest.requireActual('src/dashboard/actions/dashboardState')
      .persistDashboardLabelsColor,
  );
  const put = jest.spyOn(SupersetClient, 'put');
  const saved = {
    ...mockState.dashboardInfo.metadata,
    auto_refresh_policy: { auto_refresh_allowed: false },
    color_scheme: 'saved',
    shared_label_colors: [],
    color_scheme_domain: [],
    map_label_colors: { A: '#111111' },
  };
  const initial = {
    dashboardInfo: {
      ...mockState.dashboardInfo,
      id: 42,
      dash_edit_perm: true,
      metadata: saved,
    },
    dashboardState: {
      ...mockState.dashboardState,
      editMode: false,
      hasUnsavedChanges: false,
      labelsColorMapMustSync: true,
    },
  };
  try {
    const { store, unmount } = setupWithStore(initial);
    act(() => {
      store.dispatch(setEditMode(true));
      store.dispatch(
        dashboardInfoChanged({
          metadata: {
            ...store.getState().dashboardInfo.metadata,
            color_scheme: 'draft',
            map_label_colors: { A: '#222222' },
          },
        }),
      );
      store.dispatch(setUnsavedChanges(true));
      store.dispatch(saveDashboardFinished());
    });
    act(() => {
      jest.advanceTimersByTime(2000);
      window.dispatchEvent(new Event('beforeunload'));
    });
    unmount();
    expect(put).not.toHaveBeenCalled();
    const reloaded = setupWithStore(initial);
    await act(async () => {
      jest.advanceTimersByTime(1100);
    });
    expect(put).toHaveBeenCalledTimes(1);
    expect(JSON.parse(String(put.mock.calls[0][0].body))).toEqual({
      color_scheme_domain: [],
      map_label_colors: saved.map_label_colors,
      shared_label_colors: [],
    });
    reloaded.unmount();
  } finally {
    put.mockRestore();
    persist.mockImplementation(() => async () => undefined);
    jest.useRealTimers();
    window.featureFlags = flags;
  }
});

test('the color timer and unload wait for live hydration through preview loading, display and exit', async () => {
  const flags = window.featureFlags;
  window.featureFlags = {
    ...flags,
    AUTO_REFRESH_POLICY: true,
    VERSION_HISTORY: true,
  };
  jest.useFakeTimers();
  const persist = jest.mocked(persistDashboardLabelsColor);
  persist.mockImplementation(
    jest.requireActual('src/dashboard/actions/dashboardState')
      .persistDashboardLabelsColor,
  );
  const put = jest.spyOn(SupersetClient, 'put');
  const live = {
    ...mockState.dashboardInfo.metadata,
    auto_refresh_policy: {},
    map_label_colors: { Live: '#123456' },
  };
  const { store, unmount } = setupWithStore({
    dashboardInfo: {
      ...mockState.dashboardInfo,
      id: 42,
      dash_edit_perm: true,
      metadata: live,
    },
    dashboardState: {
      ...mockState.dashboardState,
      editMode: false,
      hasUnsavedChanges: false,
      labelsColorMapMustSync: true,
    },
  });
  const hydrate = (snapshot: boolean) => {
    const previous = store.getState();
    store.dispatch({
      type: HYDRATE_DASHBOARD,
      data: {
        ...previous,
        dashboardState: {
          editMode: false,
          hasUnsavedChanges: false,
          dashboardIsSaving: false,
          versionPreview: snapshot ? { pendingColors: live } : undefined,
        },
        dashboardInfo: {
          ...previous.dashboardInfo,
          metadata: snapshot
            ? { ...live, map_label_colors: { History: '#112244' } }
            : live,
        },
      },
    });
  };
  const checkBlocked = async () => {
    await act(async () => {
      jest.advanceTimersByTime(1100);
      window.dispatchEvent(new Event('beforeunload'));
    });
    expect(put).not.toHaveBeenCalled();
    expect(store.getState().dashboardState.labelsColorMapMustSync).toBe(true);
  };
  try {
    act(() => {
      store.dispatch(openVersionHistoryPanel('dashboard'));
      store.dispatch(
        setVersionPreview({
          entityUuid: 'dash',
          versionUuid: 'old',
          transactionId: 1,
          headline: 'Older',
          issuedAt: '2025-12-01',
        }),
      );
    });
    await checkBlocked();
    act(() => hydrate(true));
    await checkBlocked();
    act(() => {
      store.dispatch(clearVersionPreview('dash'));
    });
    await checkBlocked();
    act(() => hydrate(false));
    await act(async () => {
      jest.advanceTimersByTime(1100);
    });
    expect(put).toHaveBeenCalledTimes(1);
    expect(
      JSON.parse(String(put.mock.calls[0][0].body)).map_label_colors,
    ).toEqual(live.map_label_colors);
    expect(store.getState().dashboardState.labelsColorMapMustSync).toBe(false);
  } finally {
    unmount();
    put.mockRestore();
    persist.mockImplementation(() => async () => undefined);
    jest.useRealTimers();
    window.featureFlags = flags;
  }
});

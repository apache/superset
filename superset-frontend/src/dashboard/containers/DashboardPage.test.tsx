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
import type { ReactNode } from 'react';
import { Suspense } from 'react';
import fetchMock from 'fetch-mock';
import {
  act,
  createStore,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import {
  useDashboard,
  useDashboardCharts,
  useDashboardDatasets,
} from 'src/hooks/apiResources';
import {
  DataMask,
  DatasourceType,
  SupersetApiError,
  SupersetClient,
} from '@superset-ui/core';
import type { RootState } from 'src/dashboard/types';
import { replaceDashboardSemanticDatasets } from 'src/dashboard/actions/dashboardInfo';
import CrudThemeProvider from 'src/components/CrudThemeProvider';
import { hydrateDashboard } from 'src/dashboard/actions/hydrate';
import {
  clearDashboardHistory,
  UPDATE_COMPONENTS,
} from 'src/dashboard/actions/dashboardLayout';
import { DASHBOARD_HEADER_ID } from 'src/dashboard/util/constants';
import {
  parseRisonFilters,
  RISON_UNMATCHED_DATAMASK_ID,
} from 'src/dashboard/util/risonFilters';
import { getUrlParam, type UrlParam } from 'src/utils/urlUtils';
import {
  fetchFilterValue,
  fetchPermalinkValue,
} from 'src/dashboard/components/nativeFilters/FilterBar/keyValue';
import {
  SHARED_STATE_ATTEMPT_TIMEOUT_MS,
  SHARED_STATE_MAX_ATTEMPTS,
  SHARED_STATE_RETRY_DELAY_MS,
} from 'src/dashboard/util/loadSharedFilterState';
import {
  isFilterKeyPublishHeld,
  releaseFilterKeyPublish,
  resetFilterKeyHold,
} from 'src/dashboard/util/sharedFilterStateHold';
import { setActiveTabs } from 'src/dashboard/actions/dashboardState';
import { URL_PARAMS } from 'src/constants';
import {
  getDashboardFiltersStorageKey,
  saveDashboardFilters,
} from 'src/dashboard/util/dashboardFilterPersistence';
import { updateDataMask } from 'src/dataMask/actions';
import {
  closeVersionHistoryPanel,
  openVersionHistoryPanel,
  setVersionPreview,
} from 'src/features/versionHistory/reducer';
import { DashboardPage } from './DashboardPage';

const mockTheme = {
  id: 42,
  theme_name: 'Branded',
  json_data: '{"token":{"colorPrimary":"#1677ff"}}',
};

const mockDashboard = {
  id: 1,
  slug: null,
  url: '/superset/dashboard/1/',
  dashboard_title: 'Test Dashboard',
  thumbnail_url: null,
  published: true,
  css: null,
  json_metadata: '{}',
  position_json: '{}',
  changed_by_name: 'admin',
  changed_by: { id: 1, first_name: 'Admin', last_name: 'User' },
  changed_on: '2024-01-01T00:00:00',
  charts: [],
  editors: [],
  theme: mockTheme,
};

jest.mock('src/hooks/apiResources', () => ({
  useDashboard: jest.fn(),
  useDashboardCharts: jest.fn(),
  useDashboardDatasets: jest.fn(),
}));

jest.mock('src/dashboard/actions/hydrate', () => ({
  ...jest.requireActual('src/dashboard/actions/hydrate'),
  hydrateDashboard: jest.fn(() => ({ type: 'MOCK_HYDRATE' })),
}));

jest.mock('src/dashboard/actions/dashboardLayout', () => ({
  ...jest.requireActual('src/dashboard/actions/dashboardLayout'),
  clearDashboardHistory: jest.fn(() => ({ type: 'MOCK_CLEAR_HISTORY' })),
}));

jest.mock('src/dashboard/actions/datasources', () => ({
  ...jest.requireActual('src/dashboard/actions/datasources'),
  setDatasources: jest.fn(() => ({ type: 'MOCK_SET_DATASOURCES' })),
}));

jest.mock('src/dashboard/actions/dashboardState', () => ({
  ...jest.requireActual('src/dashboard/actions/dashboardState'),
  setDatasetsStatus: jest.fn(() => ({ type: 'MOCK_SET_DATASETS_STATUS' })),
}));

jest.mock('src/components/CrudThemeProvider', () => ({
  __esModule: true,
  default: jest.fn(({ children }: { children: ReactNode }) => (
    <div>{children}</div>
  )),
}));

jest.mock('src/dashboard/components/DashboardBuilder/DashboardBuilder', () => ({
  __esModule: true,
  default: () => <div data-testid="dashboard-builder">DashboardBuilder</div>,
}));

jest.mock('src/dashboard/components/SyncDashboardState', () => ({
  __esModule: true,
  default: () => null,
  getDashboardContextLocalStorage: () => ({}),
}));

jest.mock('src/dashboard/containers/Dashboard', () => ({
  __esModule: true,
  default: ({ children }: { children: ReactNode }) => <div>{children}</div>,
}));

jest.mock('src/components/MessageToasts/withToasts', () => ({
  useToasts: () => ({ addDangerToast: jest.fn(), addSuccessToast: jest.fn() }),
}));

jest.mock('src/dashboard/util/injectCustomCss', () => ({
  __esModule: true,
  default: () => () => {},
}));

jest.mock('src/dashboard/util/activeAllDashboardFilters', () => ({
  getAllActiveFilters: () => ({}),
  getRelevantDataMask: () => ({}),
}));

jest.mock('src/dashboard/util/activeDashboardFilters', () => ({
  getActiveFilters: () => ({}),
}));

jest.mock('src/utils/urlUtils', () => ({
  getUrlParam: jest.fn().mockReturnValue(null),
}));

const mockGetUrlParam = getUrlParam as jest.Mock;

jest.mock('src/dashboard/components/nativeFilters/FilterBar/keyValue', () => ({
  fetchFilterValue: jest.fn(),
  fetchPermalinkValue: jest.fn(),
}));

jest.mock('src/dashboard/contexts/AutoRefreshContext', () => ({
  AutoRefreshProvider: ({ children }: { children: ReactNode }) => (
    <>{children}</>
  ),
}));

const mockUseDashboard = useDashboard as jest.Mock;
const mockUseDashboardCharts = useDashboardCharts as jest.Mock;
const mockUseDashboardDatasets = useDashboardDatasets as jest.Mock;
const MockCrudThemeProvider = CrudThemeProvider as unknown as jest.Mock;

afterEach(() => {
  jest.restoreAllMocks();
});

beforeEach(() => {
  jest.clearAllMocks();
  // Tests assert against the global document.title and the unmount restore
  // effect can carry title state across tests, so reset it for isolation.
  document.title = '';
  // clearAllMocks does not reset mockImplementation — reset explicitly so
  // per-test overrides don't leak into subsequent tests.
  mockGetUrlParam.mockReset();
  mockGetUrlParam.mockReturnValue(null);
  mockUseDashboard.mockReturnValue({
    result: mockDashboard,
    error: null,
  });
  mockUseDashboardCharts.mockReturnValue({
    result: [],
    error: null,
  });
  mockUseDashboardDatasets.mockReturnValue({
    result: [],
    error: null,
    status: 'complete',
  });
});

const STOP_URL = 'glob:*/api/v1/chart/data/stop';
const stopCalls = () => fetchMock.callHistory.calls(STOP_URL);

afterEach(() => {
  fetchMock.removeRoute(STOP_URL);
});

async function renderDashboardWithChartQueries() {
  fetchMock.clearHistory();
  fetchMock.post(STOP_URL, { result: { stopped: true } }, { name: STOP_URL });
  const charts = {
    1: {
      id: 1,
      triggerQuery: false,
      chartStatus: 'loading',
      chartUpdateEndTime: null,
      latestQueryId: 'running-1',
      queryController: new AbortController(),
    },
    2: {
      id: 2,
      triggerQuery: false,
      chartStatus: 'loading',
      chartUpdateEndTime: null,
      latestQueryId: 'running-2',
      queryController: new AbortController(),
    },
    3: {
      id: 3,
      triggerQuery: false,
      chartStatus: 'success',
      chartUpdateEndTime: 1700000000000,
      latestQueryId: 'finished-3',
      queryController: new AbortController(),
    },
  };
  const store = createStore(
    {
      charts,
      dashboardInfo: { id: 1, metadata: {} },
      dashboardState: { sliceIds: [1, 2, 3] },
      nativeFilters: { filters: {} },
      dataMask: {},
    },
    reducerIndex,
  );
  const { rerender, unmount } = render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    { store, useRouter: true },
  );
  await screen.findByText('DashboardBuilder');
  expect(stopCalls()).toHaveLength(0);
  return { charts, rerender, store, unmount };
}

async function expectOnlyRunningQueriesStopped(
  charts: Record<number, { queryController: AbortController }>,
) {
  expect(charts[1].queryController.signal.aborted).toBe(true);
  expect(charts[2].queryController.signal.aborted).toBe(true);
  expect(charts[3].queryController.signal.aborted).toBe(false);
  await waitFor(() => expect(stopCalls()).toHaveLength(2));
  expect(
    stopCalls().map(call => JSON.parse(call.options.body as string)),
  ).toEqual(
    expect.arrayContaining([
      { client_id: 'running-1' },
      { client_id: 'running-2' },
    ]),
  );
  for (const call of stopCalls()) {
    expect((call.options as RequestInit).keepalive).toBe(true);
  }
}

test('unmounting the dashboard aborts and stops only its in-flight chart queries', async () => {
  const { charts, unmount } = await renderDashboardWithChartQueries();
  unmount();
  await expectOnlyRunningQueriesStopped(charts);
});

test('pagehide stops in-flight dashboard queries once across a subsequent unmount', async () => {
  const { charts, unmount } = await renderDashboardWithChartQueries();
  act(() => {
    window.dispatchEvent(new Event('pagehide'));
  });
  await expectOnlyRunningQueriesStopped(charts);

  unmount();
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(stopCalls()).toHaveLength(2);
});

test('changing idOrSlug stops in-flight chart queries from the previous dashboard', async () => {
  const { charts, rerender } = await renderDashboardWithChartQueries();
  rerender(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="2" />
    </Suspense>,
  );
  await expectOnlyRunningQueriesStopped(charts);
});

test('only a persisted pageshow retriggers the dashboard queries stopped by pagehide', async () => {
  const { charts, store } = await renderDashboardWithChartQueries();
  act(() => {
    window.dispatchEvent(new Event('pagehide'));
  });
  await expectOnlyRunningQueriesStopped(charts);

  act(() => {
    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: false }),
    );
  });
  const chartState = () => (store.getState() as unknown as RootState).charts;
  expect(chartState()).toMatchObject({
    1: { triggerQuery: false },
    2: { triggerQuery: false },
    3: { triggerQuery: false },
  });

  act(() => {
    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: true }),
    );
  });
  expect(chartState()).toMatchObject({
    1: { triggerQuery: true },
    2: { triggerQuery: true },
    3: { triggerQuery: false },
  });
});

test('page load treats an omitted semantic source as unproven despite retained Redux metadata', async () => {
  const source = {
    uid: '2__semantic_view',
    type: 'semantic_view',
    columns: [{ column_name: 'country', is_dttm: false }],
  };
  const store = createStore(
    {
      dashboardInfo: {
        id: 1,
        metadata: {},
        semanticDatasets: { dashboardId: 1, datasets: [source] },
      },
      datasources: { [source.uid]: source },
      dashboardState: { sliceIds: [] },
      dashboardLayout: { past: [], future: [], present: {} },
      nativeFilters: { filters: {} },
      dataMask: {},
    },
    reducerIndex,
  );

  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    { store, useRouter: true },
  );

  await waitFor(() =>
    expect(
      (store.getState() as unknown as RootState).dashboardInfo.semanticDatasets
        ?.datasets,
    ).toEqual([]),
  );
  expect(
    (store.getState() as unknown as RootState).datasources[source.uid],
  ).toEqual(source);
});

test('same-dashboard remount accepts freshly loaded semantic metadata after a save', async () => {
  const oldSource = {
    uid: '2__semantic_view',
    type: DatasourceType.SemanticView,
    columns: [{ column_name: 'created_at', is_dttm: true }],
  };
  const freshSource = {
    ...oldSource,
    columns: [{ column_name: 'created_at', is_dttm: false }],
  };
  mockUseDashboardDatasets.mockReturnValue({
    result: [oldSource],
    error: null,
    status: 'complete',
  });
  const store = createStore(
    {
      dashboardInfo: { id: 1, metadata: {} },
      dashboardState: { sliceIds: [] },
      dashboardLayout: { past: [], future: [], present: {} },
      nativeFilters: { filters: {} },
      dataMask: {},
    },
    reducerIndex,
  );
  const firstPage = render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    { store, useRouter: true },
  );
  await waitFor(() =>
    expect(
      (store.getState() as unknown as RootState).dashboardInfo.semanticDatasets
        ?.datasets,
    ).toEqual([oldSource]),
  );
  firstPage.unmount();

  store.dispatch(replaceDashboardSemanticDatasets(1, null, 'save', true));
  store.dispatch(replaceDashboardSemanticDatasets(1, [oldSource], 'save'));
  mockUseDashboardDatasets.mockReturnValue({
    result: [freshSource],
    error: null,
    status: 'complete',
  });
  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    { store, useRouter: true },
  );
  await waitFor(() =>
    expect(
      (store.getState() as unknown as RootState).dashboardInfo.semanticDatasets
        ?.datasets,
    ).toEqual([freshSource]),
  );
});

test('new dashboard datasets are published after that dashboard hydrates', async () => {
  const source = {
    uid: '2__semantic_view',
    type: 'semantic_view',
    columns: [{ column_name: 'country', is_dttm: false }],
  };
  mockUseDashboard.mockReturnValue({
    result: { ...mockDashboard, id: 2 },
    error: null,
  });
  mockUseDashboardDatasets.mockReturnValue({
    result: [source],
    error: null,
    status: 'complete',
  });
  const store = createStore(
    {
      dashboardInfo: { id: 1, metadata: {} },
      dashboardState: { sliceIds: [] },
      dashboardLayout: { past: [], future: [], present: {} },
      nativeFilters: { filters: {} },
      dataMask: {},
    },
    reducerIndex,
  );

  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="2" />
    </Suspense>,
    { store, useRouter: true },
  );
  await screen.findByText('DashboardBuilder');
  store.dispatch({
    type: 'DASHBOARD_INFO_UPDATED',
    newInfo: { id: 2 },
  });

  await waitFor(() =>
    expect(
      (store.getState() as unknown as RootState).dashboardInfo.semanticDatasets,
    ).toEqual({ dashboardId: 2, datasets: [source] }),
  );
});

test('passes full theme object from dashboard API response to CrudThemeProvider', async () => {
  const clientGetSpy = jest.spyOn(SupersetClient, 'get');

  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo: { id: 1, metadata: {} },
        dashboardState: { sliceIds: [] },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

  await waitFor(() => {
    expect(screen.queryByText('loading')).not.toBeInTheDocument();
  });

  expect(MockCrudThemeProvider).toHaveBeenCalledWith(
    expect.objectContaining({ theme: mockTheme }),
    expect.anything(),
  );

  // Regression guard: theme data comes from the dashboard API response,
  // not a separate /api/v1/theme/:id fetch (which would 403 for non-admin users)
  const themeCalls = clientGetSpy.mock.calls.filter(([{ endpoint }]) =>
    endpoint?.startsWith('/api/v1/theme/'),
  );
  expect(themeCalls).toHaveLength(0);
});

test('uses theme from Redux dashboardInfo when it differs from API response (Properties modal update)', async () => {
  const reduxTheme = {
    id: 99,
    theme_name: 'Updated Theme',
    json_data: '{"token":{"colorPrimary":"#ff0000"}}',
  };

  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo: { id: 1, metadata: {}, theme: reduxTheme },
        dashboardState: { sliceIds: [] },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

  await waitFor(() => {
    expect(screen.queryByText('loading')).not.toBeInTheDocument();
  });

  // Redux theme should take priority over API response theme
  expect(MockCrudThemeProvider).toHaveBeenCalledWith(
    expect.objectContaining({ theme: reduxTheme }),
    expect.anything(),
  );
});

test('document.title tracks the live Redux dashboard title after a rename, not the stale API value', async () => {
  // Renaming a dashboard updates the live title in Redux
  // (dashboardLayout HEADER meta.text) and persists via an in-SPA save with
  // no full reload, so the useDashboard() API result stays stale. The browser
  // tab title must follow the live title, otherwise a newly created dashboard
  // keeps showing "[ untitled dashboard ]" after being renamed and saved.
  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo: { id: 1, metadata: {} },
        dashboardState: { sliceIds: [] },
        dashboardLayout: {
          past: [],
          future: [],
          present: {
            [DASHBOARD_HEADER_ID]: {
              id: DASHBOARD_HEADER_ID,
              type: 'HEADER',
              meta: { text: 'Live Renamed Title' },
            },
          },
        },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

  await waitFor(() => {
    expect(screen.queryByText('loading')).not.toBeInTheDocument();
  });

  // API result (mockDashboard.dashboard_title) is 'Test Dashboard', but the
  // live title is 'Live Renamed Title' — the tab title must reflect the latter.
  await waitFor(() => {
    expect(document.title).toBe('Live Renamed Title');
  });
});

test('document.title updates when the dashboard is renamed after mount', async () => {
  // The bug is a live rename: the title is edited in Redux after the page has
  // already mounted, so the tab title must react to the change rather than only
  // reflecting the title present at initial render.
  const store = createStore(
    {
      dashboardInfo: { id: 1, metadata: {} },
      dashboardState: { sliceIds: [] },
      dashboardLayout: {
        past: [],
        future: [],
        present: {
          [DASHBOARD_HEADER_ID]: {
            id: DASHBOARD_HEADER_ID,
            type: 'HEADER',
            meta: { text: 'Title At Mount' },
          },
        },
      },
      nativeFilters: { filters: {} },
      dataMask: {},
    },
    reducerIndex,
  );

  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    { store, useRouter: true },
  );

  await waitFor(() => expect(document.title).toBe('Title At Mount'));

  // Simulate the in-SPA rename mutating the live header title.
  store.dispatch({
    type: UPDATE_COMPONENTS,
    payload: {
      nextComponents: {
        [DASHBOARD_HEADER_ID]: {
          id: DASHBOARD_HEADER_ID,
          type: 'HEADER',
          meta: { text: 'Renamed After Mount' },
        },
      },
    },
  });

  await waitFor(() => expect(document.title).toBe('Renamed After Mount'));
});

test('document.title uses the fresh API title during dashboard-to-dashboard navigation', async () => {
  // While switching dashboards in the SPA the component instance and Redux store
  // are reused, so the previous dashboard's layout (header title) lingers until
  // the new dashboard hydrates. The tab title must follow the newly loaded
  // dashboard's API title, not the stale live layout title.
  mockUseDashboard.mockReturnValue({
    result: { ...mockDashboard, id: 2, dashboard_title: 'Dashboard Two' },
    error: null,
  });

  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="2" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        // dashboardInfo still describes the previously hydrated dashboard 1.
        dashboardInfo: { id: 1, metadata: {} },
        dashboardState: { sliceIds: [] },
        dashboardLayout: {
          past: [],
          future: [],
          present: {
            [DASHBOARD_HEADER_ID]: {
              id: DASHBOARD_HEADER_ID,
              type: 'HEADER',
              meta: { text: 'Dashboard One' },
            },
          },
        },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

  await waitFor(() => {
    expect(screen.queryByText('loading')).not.toBeInTheDocument();
  });

  await waitFor(() => expect(document.title).toBe('Dashboard Two'));
});

test('document.title falls back to the API dashboard_title before the layout is hydrated', async () => {
  // Before hydration there is no HEADER component in the layout, so the tab
  // title should still come from the dashboard API response.
  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo: { id: 1, metadata: {} },
        dashboardState: { sliceIds: [] },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

  await waitFor(() => {
    expect(screen.queryByText('loading')).not.toBeInTheDocument();
  });

  await waitFor(() => {
    expect(document.title).toBe('Test Dashboard');
  });
});

test('passes null theme when Redux dashboardInfo.theme is explicitly null (theme removed)', async () => {
  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo: { id: 1, metadata: {}, theme: null },
        dashboardState: { sliceIds: [] },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

  await waitFor(() => {
    expect(screen.queryByText('loading')).not.toBeInTheDocument();
  });

  // When theme is explicitly null in Redux (removed via Properties modal),
  // CrudThemeProvider should receive null
  expect(MockCrudThemeProvider).toHaveBeenCalledWith(
    expect.objectContaining({ theme: null }),
    expect.anything(),
  );
});

test('copies currentState to filterState for legacy native_filters URL params', async () => {
  // Pre-2021 URLs encode filter selections under `currentState`. The dataMask
  // reducer uses `filterState`, so without normalization the filter panel shows
  // no active selections even though extraFormData still filters chart queries.
  mockGetUrlParam.mockImplementation((param: { name: string }) => {
    if (param.name === 'native_filters') {
      return {
        'NATIVE_FILTER-OvPTDNKc9': {
          extraFormData: {
            filters: [{ col: 'team_name', op: 'IN', val: ['MarginEdge'] }],
          },
          currentState: { value: ['MarginEdge'] },
        },
      };
    }
    return null;
  });

  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo: { id: 1, metadata: {} },
        dashboardState: { sliceIds: [] },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

  await waitFor(() => {
    expect(screen.queryByText('loading')).not.toBeInTheDocument();
  });

  expect(hydrateDashboard).toHaveBeenCalledWith(
    expect.objectContaining({
      dataMask: expect.objectContaining({
        'NATIVE_FILTER-OvPTDNKc9': expect.objectContaining({
          filterState: { value: ['MarginEdge'] },
          extraFormData: {
            filters: [{ col: 'team_name', op: 'IN', val: ['MarginEdge'] }],
          },
          currentState: { value: ['MarginEdge'] },
        }),
      }),
    }),
  );
});

test('does not overwrite filterState when modern native_filters URL format is used', async () => {
  // Modern URLs already carry `filterState`; the normalization must not clobber it.
  mockGetUrlParam.mockImplementation((param: { name: string }) => {
    if (param.name === 'native_filters') {
      return {
        'NATIVE_FILTER-OvPTDNKc9': {
          extraFormData: {
            filters: [{ col: 'team_name', op: 'IN', val: ['MarginEdge'] }],
          },
          filterState: { value: ['MarginEdge'] },
        },
      };
    }
    return null;
  });

  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo: { id: 1, metadata: {} },
        dashboardState: { sliceIds: [] },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

  await waitFor(() => {
    expect(screen.queryByText('loading')).not.toBeInTheDocument();
  });

  expect(hydrateDashboard).toHaveBeenCalledWith(
    expect.objectContaining({
      dataMask: expect.objectContaining({
        'NATIVE_FILTER-OvPTDNKc9': expect.objectContaining({
          filterState: { value: ['MarginEdge'] },
          extraFormData: {
            filters: [{ col: 'team_name', op: 'IN', val: ['MarginEdge'] }],
          },
        }),
      }),
    }),
  );

  // currentState must not have been injected
  const [[callArg]] = (hydrateDashboard as jest.Mock).mock.calls;
  expect(
    callArg.dataMask['NATIVE_FILTER-OvPTDNKc9'].currentState,
  ).toBeUndefined();
});

test.each([
  { status: 404, title: 'This dashboard does not exist' },
  { status: 403, title: 'Forbidden' },
])(
  'renders a distinct dashboard error state for status $status',
  async ({ status, title }) => {
    mockUseDashboard.mockReturnValue({
      result: null,
      error: new SupersetApiError({ status, message: title }),
    });
    mockUseDashboardCharts.mockReturnValue({
      result: null,
      error: new SupersetApiError({ status, message: title }),
    });
    mockUseDashboardDatasets.mockReturnValue({
      result: null,
      error: new SupersetApiError({ status, message: title }),
      status: 'error',
    });

    const onLoadError = jest.fn();
    render(
      <Suspense fallback="loading">
        <DashboardPage idOrSlug="404" onLoadError={onLoadError} />
      </Suspense>,
      {
        useRedux: true,
        useRouter: true,
        initialState: {
          dashboardInfo: {},
          dashboardState: { sliceIds: [] },
          nativeFilters: { filters: {} },
          dataMask: {},
        },
      },
    );

    expect(await screen.findByText(title)).toBeInTheDocument();
    // The embedded page reports this to the host as a failed load.
    expect(onLoadError).toHaveBeenCalledWith(
      expect.objectContaining({ status }),
    );
    expect(
      screen.queryByText(
        status === 403 ? 'This dashboard does not exist' : 'Forbidden',
      ),
    ).not.toBeInTheDocument();
    if (status === 403) {
      expect(
        screen.getByText("You don't have access to this dashboard."),
      ).toBeInTheDocument();
    }
    expect(screen.queryByTestId('dashboard-builder')).not.toBeInTheDocument();

    await userEvent.click(
      screen.getByRole('button', { name: 'See all dashboards' }),
    );
    expect(window.location.pathname).toBe('/dashboard/list/');
  },
);

test('clears undo history after hydrating the dashboard', async () => {
  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo: { id: 1, metadata: {} },
        dashboardState: { sliceIds: [] },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

  await waitFor(() => {
    expect(screen.queryByText('loading')).not.toBeInTheDocument();
  });

  expect(hydrateDashboard).toHaveBeenCalled();
  expect(clearDashboardHistory).toHaveBeenCalled();
  const [hydrateOrder] = (hydrateDashboard as jest.Mock).mock
    .invocationCallOrder;
  const [clearOrder] = (clearDashboardHistory as jest.Mock).mock
    .invocationCallOrder;
  expect(clearOrder).toBeGreaterThan(hydrateOrder);
});

test('document.title falls back to the app name on unmount, not the title present at mount', async () => {
  // A direct page load of a dashboard URL arrives with the dashboard name
  // already in <title>, so restoring the title seen at mount leaves the stale
  // name in the tab after navigating away.
  const titleBeforeTest = document.title;
  document.title = 'Test Dashboard';
  try {
    const { unmount } = render(
      <Suspense fallback="loading">
        <DashboardPage idOrSlug="1" />
      </Suspense>,
      {
        useRedux: true,
        useRouter: true,
        initialState: {
          dashboardInfo: { id: 1, metadata: {} },
          dashboardState: { sliceIds: [] },
          nativeFilters: { filters: {} },
          dataMask: {},
        },
      },
    );

    await waitFor(() => {
      expect(screen.queryByText('loading')).not.toBeInTheDocument();
    });
    await waitFor(() => expect(document.title).toBe('Test Dashboard'));

    unmount();

    expect(document.title).toBe('Superset');
  } finally {
    document.title = titleBeforeTest;
  }
});

const mockFetchFilterValue = fetchFilterValue as jest.Mock;
const mockFetchPermalinkValue = fetchPermalinkValue as jest.Mock;

const FAILED_BANNER = /couldn.t load the filters from this link/;
const EXPIRED_BANNER = /filters from this link have expired/;
const STALL_TOTAL_MS =
  SHARED_STATE_MAX_ATTEMPTS * SHARED_STATE_ATTEMPT_TIMEOUT_MS +
  (SHARED_STATE_MAX_ATTEMPTS - 1) * SHARED_STATE_RETRY_DELAY_MS;

const renderWithUrlParam = (
  paramName: string,
  value = 'abc123',
  dashboardInfo: object = { id: 1, metadata: {} },
) => {
  mockGetUrlParam.mockImplementation((param: { name: string }) =>
    param.name === paramName ? value : null,
  );
  return render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo,
        dashboardState: { sliceIds: [] },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );
};
const renderWithFilterKey = () => renderWithUrlParam('native_filters_key');
const renderWithPermalink = () => renderWithUrlParam('permalink_key', 'perma');

const neverResolves = () => new Promise(() => {});

afterEach(() => {
  resetFilterKeyHold();
});

test('shows the shared-view loading message while the saved filters load', async () => {
  mockFetchFilterValue.mockReturnValue(neverResolves());
  // Dashboard info is empty until the first hydrate, so the loading branch shows.
  renderWithUrlParam('native_filters_key', 'abc123', {});

  const message = await screen.findByText('Loading the view shared with you…');
  expect(message).toBeInTheDocument();
  // <output> carries the implicit status role for screen readers.
  expect(message.tagName).toBe('OUTPUT');
});

test('applies the saved filter state when the request resolves', async () => {
  const savedMask = {
    'NATIVE_FILTER-1': { id: 'NATIVE_FILTER-1', filterState: { value: ['a'] } },
  };
  mockFetchFilterValue.mockResolvedValue(savedMask);
  renderWithFilterKey();

  await waitFor(() => {
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({ dataMask: savedMask }),
    );
  });
  expect(screen.queryByText(FAILED_BANNER)).not.toBeInTheDocument();
  expect(isFilterKeyPublishHeld()).toBe(false);
});

test('retries quietly after a failed attempt and applies the state', async () => {
  const savedMask = { 'NATIVE_FILTER-1': { id: 'NATIVE_FILTER-1' } };
  mockFetchFilterValue
    .mockRejectedValueOnce(new Error('network'))
    .mockResolvedValueOnce(savedMask);
  renderWithFilterKey();

  await waitFor(() => {
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({ dataMask: savedMask }),
    );
  });
  expect(mockFetchFilterValue).toHaveBeenCalledTimes(2);
  expect(screen.queryByText(FAILED_BANNER)).not.toBeInTheDocument();
});

test('shows a banner with Try again and hydrates with defaults when every attempt stalls', async () => {
  jest.useFakeTimers();
  try {
    mockFetchFilterValue.mockReturnValue(neverResolves());
    renderWithFilterKey();
    // The lazy-loaded dashboard body must resolve before the page effect (and
    // its timeout) starts, so wait for the fetch before advancing the clock.
    await waitFor(() => expect(mockFetchFilterValue).toHaveBeenCalled());

    await act(async () => {
      await jest.advanceTimersByTimeAsync(STALL_TOTAL_MS - 1000);
    });
    expect(hydrateDashboard).not.toHaveBeenCalled();

    await act(async () => {
      await jest.advanceTimersByTimeAsync(1000);
    });
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({ dataMask: {} }),
    );
    expect(mockFetchFilterValue).toHaveBeenCalledTimes(
      SHARED_STATE_MAX_ATTEMPTS,
    );
    expect(await screen.findByText(FAILED_BANNER)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Try again' }),
    ).toBeInTheDocument();
    expect(isFilterKeyPublishHeld()).toBe(true);
  } finally {
    jest.useRealTimers();
  }
});

test('shows an expired banner without Try again when the key is gone', async () => {
  mockFetchFilterValue.mockRejectedValue({ status: 404 });
  renderWithFilterKey();

  expect(await screen.findByText(EXPIRED_BANNER)).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Try again' }),
  ).not.toBeInTheDocument();
  expect(mockFetchFilterValue).toHaveBeenCalledTimes(1);
  expect(hydrateDashboard).toHaveBeenCalledWith(
    expect.objectContaining({ dataMask: {} }),
  );
});

test('the banner can be dismissed', async () => {
  mockFetchFilterValue.mockRejectedValue({ status: 404 });
  renderWithFilterKey();

  await screen.findByText(EXPIRED_BANNER);
  await userEvent.click(screen.getByRole('button', { name: /close/i }));

  await waitFor(() => {
    expect(screen.queryByText(EXPIRED_BANNER)).not.toBeInTheDocument();
  });
});

test('Try again reloads with the original key and clears the banner', async () => {
  mockFetchFilterValue
    .mockRejectedValueOnce(new Error('network'))
    .mockRejectedValueOnce(new Error('network'))
    .mockResolvedValue({ 'NATIVE_FILTER-1': { id: 'NATIVE_FILTER-1' } });
  renderWithFilterKey();

  await screen.findByText(FAILED_BANNER);
  expect(isFilterKeyPublishHeld()).toBe(true);
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }));

  await waitFor(() => {
    expect(screen.queryByText(FAILED_BANNER)).not.toBeInTheDocument();
  });
  expect(mockFetchFilterValue).toHaveBeenLastCalledWith(
    1,
    'abc123',
    expect.any(AbortSignal),
  );
  expect(isFilterKeyPublishHeld()).toBe(false);
});

test('applies a permalink state when the request resolves', async () => {
  mockFetchPermalinkValue.mockResolvedValue({
    state: { dataMask: { 'NATIVE_FILTER-1': { id: 'NATIVE_FILTER-1' } } },
  });
  renderWithPermalink();

  await waitFor(() => {
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({
        dataMask: { 'NATIVE_FILTER-1': { id: 'NATIVE_FILTER-1' } },
      }),
    );
  });
});

test('shows the banner and hydrates with defaults when a permalink request fails', async () => {
  mockFetchPermalinkValue.mockRejectedValue(new Error('network'));
  renderWithPermalink();

  expect(await screen.findByText(FAILED_BANNER)).toBeInTheDocument();
  expect(mockFetchPermalinkValue).toHaveBeenCalledTimes(
    SHARED_STATE_MAX_ATTEMPTS,
  );
  expect(hydrateDashboard).toHaveBeenCalledWith(
    expect.objectContaining({ dataMask: {} }),
  );
});

test('does not hydrate when unmounted while the saved filter state is loading', async () => {
  let resolveValue: (value: unknown) => void = () => {};
  mockFetchFilterValue.mockReturnValue(
    new Promise(resolve => {
      resolveValue = resolve;
    }),
  );
  const { unmount } = renderWithFilterKey();
  await waitFor(() => expect(mockFetchFilterValue).toHaveBeenCalled());

  unmount();
  const [[, , signal]] = mockFetchFilterValue.mock.calls;
  expect(signal.aborted).toBe(true);
  await act(async () => {
    resolveValue({ 'NATIVE_FILTER-1': { id: 'NATIVE_FILTER-1' } });
  });

  expect(hydrateDashboard).not.toHaveBeenCalled();
  expect(mockFetchFilterValue).toHaveBeenCalledTimes(1);
});

test('does not hydrate when unmounted while the permalink is loading', async () => {
  let resolveValue: (value: unknown) => void = () => {};
  mockFetchPermalinkValue.mockReturnValue(
    new Promise(resolve => {
      resolveValue = resolve;
    }),
  );
  const { unmount } = renderWithPermalink();
  await waitFor(() => expect(mockFetchPermalinkValue).toHaveBeenCalled());

  unmount();
  await act(async () => {
    resolveValue({ state: { dataMask: {} } });
  });

  expect(hydrateDashboard).not.toHaveBeenCalled();
});

test('does not hydrate a previous dashboard when the dashboard changes mid-fetch', async () => {
  let resolveValue: (value: unknown) => void = () => {};
  mockFetchFilterValue.mockReturnValueOnce(
    new Promise(resolve => {
      resolveValue = resolve;
    }),
  );
  const { rerender } = renderWithFilterKey();
  await waitFor(() => expect(mockFetchFilterValue).toHaveBeenCalledTimes(1));

  mockFetchFilterValue.mockResolvedValue({
    'NATIVE_FILTER-B': { id: 'NATIVE_FILTER-B' },
  });
  mockUseDashboard.mockReturnValue({
    result: { ...mockDashboard, id: 2 },
    error: null,
  });
  rerender(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="2" />
    </Suspense>,
  );
  const [[, , firstSignal]] = mockFetchFilterValue.mock.calls;
  await waitFor(() => expect(firstSignal.aborted).toBe(true));

  await act(async () => {
    resolveValue({ 'NATIVE_FILTER-A': { id: 'NATIVE_FILTER-A' } });
  });
  await waitFor(() => expect(hydrateDashboard).toHaveBeenCalled());

  const hydrated = (hydrateDashboard as jest.Mock).mock.calls.map(
    ([arg]) => arg,
  );
  expect(hydrated.every(arg => arg.dashboard.id === 2)).toBe(true);
  expect(hydrated.some(arg => 'NATIVE_FILTER-A' in (arg.dataMask ?? {}))).toBe(
    false,
  );
});

test('Try again on a permalink restores tabs, chart states and anchor like the first load', async () => {
  const state = {
    dataMask: { 'NATIVE_FILTER-1': { id: 'NATIVE_FILTER-1' } },
    activeTabs: ['TAB-1'],
    chartStates: { 5: { state: 'x' } },
    anchor: 'CHART-5',
  };
  mockFetchPermalinkValue
    .mockRejectedValueOnce(new Error('network'))
    .mockRejectedValueOnce(new Error('network'))
    .mockResolvedValue({ state });
  renderWithPermalink();

  await screen.findByText(FAILED_BANNER);
  (hydrateDashboard as jest.Mock).mockClear();
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }));

  await waitFor(() => {
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({
        dataMask: state.dataMask,
        activeTabs: state.activeTabs,
        chartStates: state.chartStates,
      }),
    );
  });
  await waitFor(() => {
    expect(screen.queryByText(FAILED_BANNER)).not.toBeInTheDocument();
  });
});

// The address bar is rewritten by the active-tabs sync once the page hydrates,
// so what a retry sees there is not what the link carried.
test.each([
  ['the link names tabs', 'TAB-link', 'TAB-fallback', ['TAB-link']],
  ['the link names no tabs', null, 'TAB-fallback', ['TAB-saved']],
])(
  'Try again uses the tabs from when the link was opened when %s',
  async (_label, linkTabs, tabsInAddressBarOnRetry, expectedTabs) => {
    let tabsInAddressBar = linkTabs;
    mockGetUrlParam.mockImplementation((param: { name: string }) => {
      if (param.name === 'permalink_key') return 'perma';
      if (param.name === 'active_tabs') return tabsInAddressBar;
      return null;
    });
    mockFetchPermalinkValue
      .mockRejectedValueOnce(new Error('network'))
      .mockRejectedValueOnce(new Error('network'))
      .mockResolvedValue({
        state: { dataMask: {}, activeTabs: ['TAB-saved'] },
      });
    render(
      <Suspense fallback="loading">
        <DashboardPage idOrSlug="1" />
      </Suspense>,
      {
        useRedux: true,
        useRouter: true,
        initialState: {
          dashboardInfo: { id: 1, metadata: {} },
          dashboardState: { sliceIds: [] },
          nativeFilters: { filters: {} },
          dataMask: {},
        },
      },
    );

    await screen.findByText(FAILED_BANNER);
    // The failed load hydrated with defaults and the sync wrote a fallback tab.
    tabsInAddressBar = tabsInAddressBarOnRetry;
    (hydrateDashboard as jest.Mock).mockClear();
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));

    await waitFor(() => {
      expect(hydrateDashboard).toHaveBeenCalledWith(
        expect.objectContaining({ activeTabs: expectedTabs }),
      );
    });
  },
);

test('the banner goes away once the viewer changes a filter', async () => {
  mockFetchFilterValue.mockRejectedValue(new Error('network'));
  renderWithFilterKey();

  await screen.findByText(FAILED_BANNER);
  expect(isFilterKeyPublishHeld()).toBe(true);
  act(() => {
    releaseFilterKeyPublish();
  });

  await waitFor(() => {
    expect(screen.queryByText(FAILED_BANNER)).not.toBeInTheDocument();
  });
});

test('switching dashboards mid-retry does not leave Try again stuck loading', async () => {
  mockFetchFilterValue.mockRejectedValue(new Error('network'));
  const { rerender } = renderWithFilterKey();
  await screen.findByText(FAILED_BANNER);

  // Try again stalls; then the page moves on to another dashboard that also
  // falls back. Its Try again button must not be stuck in the loading state.
  mockFetchFilterValue.mockReturnValueOnce(neverResolves());
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
  await waitFor(() =>
    expect(screen.getByRole('button', { name: /Try again/ })).toHaveClass(
      'ant-btn-loading',
    ),
  );

  mockFetchFilterValue.mockRejectedValue(new Error('network'));
  mockUseDashboard.mockReturnValue({
    result: { ...mockDashboard, id: 2 },
    error: null,
  });
  rerender(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="2" />
    </Suspense>,
  );

  await waitFor(() =>
    expect(screen.getByRole('button', { name: /Try again/ })).not.toHaveClass(
      'ant-btn-loading',
    ),
  );
});

test.each(['filter key', 'permalink'])(
  'a viewer filter change cancels an in-flight %s retry and ignores its late response',
  async kind => {
    const fetchValue =
      kind === 'filter key' ? mockFetchFilterValue : mockFetchPermalinkValue;
    fetchValue.mockRejectedValue(new Error('network'));
    if (kind === 'filter key') renderWithFilterKey();
    else renderWithPermalink();
    await screen.findByText(FAILED_BANNER);

    let resolveRetry: (value: unknown) => void = () => {};
    fetchValue.mockReturnValueOnce(
      new Promise(resolve => {
        resolveRetry = resolve;
      }),
    );
    (hydrateDashboard as jest.Mock).mockClear();
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(fetchValue).toHaveBeenCalledTimes(3));
    const [, , retryCall] = fetchValue.mock.calls;
    const signal = retryCall[kind === 'filter key' ? 2 : 1] as AbortSignal;

    act(() => releaseFilterKeyPublish());
    expect(screen.queryByText(FAILED_BANNER)).not.toBeInTheDocument();
    // Resolve even after cancellation to model a transport ignoring abort.
    const savedMask = { 'NATIVE_FILTER-saved': { id: 'NATIVE_FILTER-saved' } };
    await act(async () => {
      resolveRetry(
        kind === 'filter key' ? savedMask : { state: { dataMask: savedMask } },
      );
    });
    expect(hydrateDashboard).not.toHaveBeenCalled();
    expect(signal.aborted).toBe(true);
    expect(fetchValue).toHaveBeenCalledTimes(3);
    expect(isFilterKeyPublishHeld()).toBe(false);
    expect(screen.queryByText(FAILED_BANNER)).not.toBeInTheDocument();
  },
);

test.each([null, '', '   ', 'TAB-explicit'])(
  'preserves permalink tabs during SPA navigation with explicit tabs %s',
  async explicitTab => {
    const search = new URLSearchParams({ permalink_key: 'saved-dashboard' });
    if (explicitTab !== null) search.set('active_tabs', explicitTab);
    window.history.replaceState({}, '', `/dashboard/1/?${search}`);
    jest
      .mocked(getUrlParam)
      .mockImplementation((param: UrlParam) =>
        new URLSearchParams(window.location.search).get(param.name),
      );
    type PermalinkValue = Awaited<ReturnType<typeof fetchPermalinkValue>>;
    let resolvePermalink!: (value: PermalinkValue) => void;
    const permalinkValue: PermalinkValue = {
      dashboardId: '1',
      state: { activeTabs: ['TAB-saved'], dataMask: {}, anchor: '' },
    };
    mockFetchPermalinkValue.mockReturnValueOnce(
      new Promise<PermalinkValue>(resolve => {
        resolvePermalink = resolve;
      }),
    );

    const { unmount } = render(
      <Suspense fallback="loading">
        <DashboardPage idOrSlug="1" />
      </Suspense>,
      {
        useRedux: true,
        useRouter: true,
        initialState: {
          dashboardInfo: { id: 1, metadata: {} },
          dashboardState: { sliceIds: [], activeTabs: ['TAB-previous'] },
          nativeFilters: { filters: {} },
          dataMask: {},
        },
      },
    );

    try {
      await waitFor(() => expect(mockFetchPermalinkValue).toHaveBeenCalled());
      expect(
        new URLSearchParams(window.location.search).get('active_tabs'),
      ).toBe(explicitTab);
      resolvePermalink(permalinkValue);
      await waitFor(() =>
        expect(hydrateDashboard).toHaveBeenCalledWith(
          expect.objectContaining({
            activeTabs: [explicitTab?.trim() || 'TAB-saved'],
          }),
        ),
      );
    } finally {
      resolvePermalink(permalinkValue);
      unmount();
      window.history.replaceState({}, '', '/');
    }
  },
);

test('syncs active tabs to the URL once the permalink hydration lands', async () => {
  window.history.replaceState({}, '', '/dashboard/1/?permalink_key=saved');
  mockGetUrlParam.mockImplementation((param: UrlParam) =>
    new URLSearchParams(window.location.search).get(param.name),
  );
  mockFetchPermalinkValue.mockResolvedValueOnce({
    dashboardId: '1',
    state: { activeTabs: ['TAB-saved'], dataMask: {}, anchor: '' },
  });
  jest.mocked(hydrateDashboard).mockImplementationOnce(
    (({ activeTabs }: { activeTabs: string[] }) =>
      (dispatch: (action: unknown) => void) =>
        dispatch(
          setActiveTabs(activeTabs),
        )) as unknown as typeof hydrateDashboard,
  );
  const store = createStore(
    {
      dashboardInfo: { id: 1, metadata: {} },
      dashboardState: { sliceIds: [], activeTabs: ['TAB-previous'] },
      dashboardLayout: {
        past: [],
        future: [],
        present: {
          ROOT_ID: { type: 'ROOT', children: ['TABS-root'] },
          'TABS-root': { type: 'TABS', children: ['TAB-saved', 'TAB-other'] },
          'TAB-saved': { type: 'TAB', children: [], meta: { text: 'Saved' } },
          'TAB-other': { type: 'TAB', children: [], meta: { text: 'Other' } },
        },
      },
      nativeFilters: { filters: {} },
      dataMask: {},
    },
    reducerIndex,
  );
  const activeTabsParam = () =>
    new URLSearchParams(window.location.search).get('active_tabs');

  const { unmount } = render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    { store, useRouter: true },
  );

  try {
    await waitFor(() => expect(activeTabsParam()).toBe('saved'));

    store.dispatch(setActiveTabs(['TAB-other']));
    await waitFor(() => expect(activeTabsParam()).toBe('other'));
  } finally {
    unmount();
    window.history.replaceState({}, '', '/');
  }
});

test.each([
  ['no deep link', '', '', []],
  ['a hash', '#TAB-A', '', ['ROOT_ID', 'TABS-root', 'TAB-A']],
  [
    'a focused chart',
    '',
    `&${URL_PARAMS.dashboardFocusedChart.name}=1`,
    ['ROOT_ID', 'TABS-root', 'TAB-A'],
  ],
])(
  'with explicit active_tabs and %s, the retained click path ends up %j',
  async (_name, hash, extraSearch, expectedPath) => {
    window.history.replaceState(
      {},
      '',
      `/dashboard/1/?active_tabs=TAB-B${extraSearch}${hash}`,
    );
    mockGetUrlParam.mockImplementation((param: UrlParam) =>
      new URLSearchParams(window.location.search).get(param.name),
    );
    const store = createStore(
      {
        dashboardInfo: { id: 1, metadata: {} },
        dashboardState: {
          sliceIds: [],
          directPathToChild: ['ROOT_ID', 'TABS-root', 'TAB-A'],
        },
        dashboardLayout: { past: [], future: [], present: {} },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
      reducerIndex,
    );

    const { unmount } = render(
      <Suspense fallback="loading">
        <DashboardPage idOrSlug="1" />
      </Suspense>,
      { store, useRouter: true },
    );

    try {
      await waitFor(() => expect(hydrateDashboard).toHaveBeenCalled());
      expect(
        (store.getState() as unknown as RootState).dashboardState
          .directPathToChild,
      ).toEqual(expectedPath);
    } finally {
      unmount();
      window.history.replaceState({}, '', '/');
    }
  },
);

test('withholds the builder until this load hydrates despite retained Redux state', async () => {
  window.history.replaceState({}, '', '/dashboard/1/?permalink_key=saved');
  mockGetUrlParam.mockImplementation((param: UrlParam) =>
    new URLSearchParams(window.location.search).get(param.name),
  );
  type PermalinkValue = Awaited<ReturnType<typeof fetchPermalinkValue>>;
  let resolvePermalink!: (value: PermalinkValue) => void;
  const permalinkValue: PermalinkValue = {
    dashboardId: '1',
    state: { activeTabs: ['TAB-saved'], dataMask: {}, anchor: '' },
  };
  mockFetchPermalinkValue.mockReturnValueOnce(
    new Promise<PermalinkValue>(resolve => {
      resolvePermalink = resolve;
    }),
  );

  const { unmount } = render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo: { id: 1, metadata: {} },
        dashboardState: { sliceIds: [], activeTabs: ['TAB-previous'] },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

  try {
    await waitFor(() => expect(mockFetchPermalinkValue).toHaveBeenCalled());
    expect(screen.queryByText('DashboardBuilder')).not.toBeInTheDocument();

    resolvePermalink(permalinkValue);
    expect(await screen.findByText('DashboardBuilder')).toBeInTheDocument();
  } finally {
    resolvePermalink(permalinkValue);
    unmount();
    window.history.replaceState({}, '', '/');
  }
});

test('a superseded permalink lookup neither hydrates nor mounts the builder', async () => {
  window.history.replaceState({}, '', '/dashboard/1/?permalink_key=saved');
  mockGetUrlParam.mockImplementation((param: UrlParam) =>
    new URLSearchParams(window.location.search).get(param.name),
  );
  type PermalinkValue = Awaited<ReturnType<typeof fetchPermalinkValue>>;
  const permalinkValue: PermalinkValue = {
    dashboardId: '1',
    state: { activeTabs: ['TAB-saved'], dataMask: {}, anchor: '' },
  };
  const resolvers: Array<(value: PermalinkValue) => void> = [];
  mockFetchPermalinkValue.mockImplementation(
    () =>
      new Promise<PermalinkValue>(resolve => {
        resolvers.push(resolve);
      }),
  );
  const page = (
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>
  );

  const { rerender, unmount } = render(page, {
    useRedux: true,
    useRouter: true,
    initialState: {
      dashboardInfo: { id: 1, metadata: {} },
      dashboardState: { sliceIds: [], activeTabs: ['TAB-previous'] },
      nativeFilters: { filters: {} },
      dataMask: {},
    },
  });

  try {
    await waitFor(() => expect(resolvers).toHaveLength(1));
    mockUseDashboard.mockReturnValue({ result: undefined, error: null });
    rerender(page);
    mockUseDashboard.mockReturnValue({ result: mockDashboard, error: null });
    rerender(page);
    await waitFor(() => expect(resolvers).toHaveLength(2));

    await act(async () => {
      resolvers[0](permalinkValue);
    });
    expect(hydrateDashboard).not.toHaveBeenCalled();
    expect(screen.queryByText('DashboardBuilder')).not.toBeInTheDocument();

    resolvers[1](permalinkValue);
    expect(await screen.findByText('DashboardBuilder')).toBeInTheDocument();
    expect(hydrateDashboard).toHaveBeenCalledTimes(1);
  } finally {
    resolvers.forEach(resolve => resolve(permalinkValue));
    unmount();
    window.history.replaceState({}, '', '/');
  }
});

test('a new idOrSlug for the same dashboard id withholds the builder until its lookup resolves', async () => {
  window.history.replaceState({}, '', '/dashboard/1/');
  mockGetUrlParam.mockImplementation((param: UrlParam) =>
    new URLSearchParams(window.location.search).get(param.name),
  );
  type PermalinkValue = Awaited<ReturnType<typeof fetchPermalinkValue>>;
  let resolvePermalink!: (value: PermalinkValue) => void;
  const permalinkValue: PermalinkValue = {
    dashboardId: '1',
    state: { activeTabs: ['TAB-saved'], dataMask: {}, anchor: '' },
  };
  mockFetchPermalinkValue.mockReturnValueOnce(
    new Promise<PermalinkValue>(resolve => {
      resolvePermalink = resolve;
    }),
  );
  const renderPage = (idOrSlug: string) => (
    <Suspense fallback="loading">
      <DashboardPage idOrSlug={idOrSlug} />
    </Suspense>
  );

  const { rerender, unmount } = render(renderPage('1'), {
    useRedux: true,
    useRouter: true,
    initialState: {
      dashboardInfo: { id: 1, metadata: {} },
      dashboardState: { sliceIds: [], activeTabs: ['TAB-previous'] },
      nativeFilters: { filters: {} },
      dataMask: {},
    },
  });

  try {
    expect(await screen.findByText('DashboardBuilder')).toBeInTheDocument();

    window.history.replaceState({}, '', '/dashboard/my-slug/?permalink_key=K');
    mockUseDashboard.mockReturnValue({ result: undefined, error: null });
    rerender(renderPage('my-slug'));
    mockUseDashboard.mockReturnValue({ result: mockDashboard, error: null });
    rerender(renderPage('my-slug'));

    await waitFor(() => expect(mockFetchPermalinkValue).toHaveBeenCalled());
    expect(screen.queryByText('DashboardBuilder')).not.toBeInTheDocument();
    expect(
      new URLSearchParams(window.location.search).get('active_tabs'),
    ).toBeNull();

    resolvePermalink(permalinkValue);
    expect(await screen.findByText('DashboardBuilder')).toBeInTheDocument();
  } finally {
    resolvePermalink?.(permalinkValue);
    unmount();
    window.history.replaceState({}, '', '/');
  }
});

const renderPage = (idOrSlug: string) =>
  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug={idOrSlug} />
    </Suspense>,
    {
      useRedux: true,
      useRouter: true,
      initialState: {
        dashboardInfo: { id: 1, metadata: {} },
        dashboardState: { sliceIds: [] },
        nativeFilters: { filters: {} },
        dataMask: {},
      },
    },
  );

const limitsGets = (spy: jest.SpyInstance) =>
  spy.mock.calls.filter(([{ endpoint }]) =>
    endpoint?.includes('/time_range_limits/'),
  );

test('time range limits on: one policy GET with the dashboard id, also when opened by slug', async () => {
  window.featureFlags = { TIME_RANGE_LIMITS: true };
  const clientGetSpy = jest
    .spyOn(SupersetClient, 'get')
    .mockResolvedValue({ json: { result: {} } } as never);

  renderPage('my-slug');

  await waitFor(() => expect(limitsGets(clientGetSpy)).toHaveLength(1));
  expect(limitsGets(clientGetSpy)[0][0]).toEqual({
    endpoint: '/api/v1/dashboard/1/time_range_limits/',
    timeout: 10000,
    fetchRetryOptions: { retries: 0 },
  });
  window.featureFlags = {};
});

test('time range limits flag off: no policy GET', async () => {
  window.featureFlags = {};
  const clientGetSpy = jest.spyOn(SupersetClient, 'get');

  renderPage('1');

  await waitFor(() => {
    expect(screen.queryByText('loading')).not.toBeInTheDocument();
  });
  expect(limitsGets(clientGetSpy)).toHaveLength(0);
});

const SAVED_USER_ID = 5;
const countryFilterConfig = {
  id: 'NATIVE_FILTER-country',
  type: 'NATIVE_FILTER',
  name: 'Country',
  filterType: 'filter_select',
  targets: [{ datasetId: 1, column: { name: 'country' } }],
  controlValues: { multiSelect: true },
};
const savedCountryMask: DataMask & { id: string } = {
  id: 'NATIVE_FILTER-country',
  extraFormData: { filters: [{ col: 'country', op: 'IN', val: ['FR'] }] },
  filterState: { value: ['FR'] },
};
const liveCountryMask: DataMask & { id: string } = {
  id: 'NATIVE_FILTER-country',
  extraFormData: { filters: [{ col: 'country', op: 'IN', val: ['DE'] }] },
  filterState: { value: ['DE'] },
};
const savedFiltersKey = getDashboardFiltersStorageKey(SAVED_USER_ID, 1);

const seedSavedFilters = () =>
  saveDashboardFilters({
    dashboardId: 1,
    userId: SAVED_USER_ID,
    dataMask: { [savedCountryMask.id]: savedCountryMask },
    filters: [countryFilterConfig],
  });

const savedFilterValue = () => {
  const raw = localStorage.getItem(savedFiltersKey);
  return raw ? JSON.parse(raw).dataMask : null;
};

const renderPersistingDashboard = ({
  guest = false,
  filters = [countryFilterConfig] as object[],
} = {}) => {
  mockUseDashboard.mockReturnValue({
    result: {
      ...mockDashboard,
      metadata: { native_filter_configuration: filters },
    },
    error: null,
  });
  const store = createStore(
    {
      dashboardInfo: { id: 1, metadata: {} },
      dashboardState: { sliceIds: [] },
      nativeFilters: {
        filters: { [countryFilterConfig.id]: countryFilterConfig },
      },
      dataMask: { [liveCountryMask.id]: liveCountryMask },
      user: guest ? {} : { userId: SAVED_USER_ID },
    },
    reducerIndex,
  );
  render(
    <Suspense fallback="loading">
      <DashboardPage idOrSlug="1" />
    </Suspense>,
    { useRedux: true, useRouter: true, store },
  );
  return store;
};

const waitForHydration = () =>
  waitFor(() => expect(hydrateDashboard).toHaveBeenCalled());

const hydratedDataMask = () =>
  (hydrateDashboard as jest.Mock).mock.calls.at(-1)[0].dataMask;

const viewerChangesAFilter = () =>
  act(() => {
    releaseFilterKeyPublish();
  });

afterEach(() => {
  localStorage.clear();
  window.history.replaceState({}, '', '/');
});

test("restores the viewer's saved filter selections when the URL has no filter state", async () => {
  seedSavedFilters();
  renderPersistingDashboard();

  await waitForHydration();
  expect(hydratedDataMask()).toEqual({
    [savedCountryMask.id]: savedCountryMask,
  });
});

test('does not restore saved selections for a guest without a user id', async () => {
  seedSavedFilters();
  renderPersistingDashboard({ guest: true });

  await waitForHydration();
  expect(hydratedDataMask()).toEqual({});
});

test('a filter key in the URL wins over saved selections', async () => {
  seedSavedFilters();
  const linkMask = { 'NATIVE_FILTER-country': liveCountryMask };
  mockFetchFilterValue.mockResolvedValue(linkMask);
  mockGetUrlParam.mockImplementation((param: { name: string }) =>
    param.name === 'native_filters_key' ? 'abc123' : null,
  );
  renderPersistingDashboard();

  await waitForHydration();
  expect(hydratedDataMask()).toEqual(linkMask);
});

test('URL filters (?f=) skip saved selections instead of merging with them', async () => {
  seedSavedFilters();
  window.history.replaceState({}, '', '/?f=(region:EMEA)');
  renderPersistingDashboard();

  await waitForHydration();
  expect(hydratedDataMask()[savedCountryMask.id]).toBeUndefined();
});

// Removing a URL Filters chip rebuilds the remaining filters from the URL, so
// the URL has to carry the column name the routed clause was applied with.
test('URL filters routed past a native filter are rewritten with its column name', async () => {
  window.history.replaceState({}, '', '/?f=(NOT:(Country:USA))');
  renderPersistingDashboard();

  await waitForHydration();
  expect(
    hydratedDataMask()[RISON_UNMATCHED_DATAMASK_ID].extraFormData.filters,
  ).toEqual([{ col: 'country', op: '!=', val: 'USA' }]);
  expect(new URLSearchParams(window.location.search).get('f')).toBe(
    '(NOT:(country:USA))',
  );
});

const routedCountryClauses = [
  { subject: 'country', operator: '!=', comparator: 'USA' },
  { subject: 'country', operator: '!=', comparator: 'Canada' },
];

const urlClauses = () =>
  parseRisonFilters(new URLSearchParams(window.location.search).get('f') ?? '');

// Two routed clauses on one column both apply under the native column name, so
// both are written back to the URL with that spelling.
test('URL filters keep every routed clause on one column when rewritten', async () => {
  window.history.replaceState({}, '', '/?f=(NOT:(Country:USA,country:Canada))');
  renderPersistingDashboard();

  await waitForHydration();
  expect(
    hydratedDataMask()[RISON_UNMATCHED_DATAMASK_ID].extraFormData.filters,
  ).toHaveLength(2);
  expect(urlClauses()).toHaveLength(2);
  expect(urlClauses()).toEqual(expect.arrayContaining(routedCountryClauses));
});

// Both spellings become the native column name, which makes the clauses equal.
test('URL filters that become the same clause are written to the URL once', async () => {
  window.history.replaceState({}, '', '/?f=(NOT:(Country:USA,country:USA))');
  renderPersistingDashboard();

  await waitForHydration();
  expect(urlClauses()).toEqual([
    { subject: 'country', operator: '!=', comparator: 'USA' },
  ]);
});

// With a clause injected into a native filter, the injected clause leaves the
// URL and the routed clauses on the same column stay.
test('URL filters keep routed clauses when a clause was injected', async () => {
  window.history.replaceState(
    {},
    '',
    '/?f=(Country:FR,NOT:(Country:USA,country:Canada))',
  );
  renderPersistingDashboard();

  await waitForHydration();
  expect(hydratedDataMask()[countryFilterConfig.id].filterState.value).toEqual([
    'FR',
  ]);
  expect(urlClauses()).toHaveLength(2);
  expect(urlClauses()).toEqual(expect.arrayContaining(routedCountryClauses));
});

// Both bounds fit in the range filter, so nothing is left in the URL to be
// injected over them on a reload.
test('URL filters with both inclusive bounds fill a range filter and leave the URL', async () => {
  const yearFilterConfig = {
    id: 'NATIVE_FILTER-year',
    type: 'NATIVE_FILTER',
    name: 'Year',
    filterType: 'filter_range',
    targets: [{ datasetId: 1, column: { name: 'year' } }],
  };
  window.history.replaceState({}, '', '/?f=(year:(gte:2020,lte:2024))');
  renderPersistingDashboard({ filters: [yearFilterConfig] });

  await waitForHydration();
  expect(hydratedDataMask()[yearFilterConfig.id].filterState.value).toEqual([
    2020, 2024,
  ]);
  expect(hydratedDataMask()[RISON_UNMATCHED_DATAMASK_ID]).toBeUndefined();
  expect(new URLSearchParams(window.location.search).has('f')).toBe(false);
});

test('does not save the loaded selections until the viewer changes a filter', async () => {
  renderPersistingDashboard();
  await waitForHydration();

  expect(savedFilterValue()).toBeNull();

  viewerChangesAFilter();
  await waitFor(() => {
    expect(savedFilterValue()).toEqual({
      [liveCountryMask.id]: liveCountryMask,
    });
  });
});

test("a shared link's filters never replace saved selections on their own", async () => {
  seedSavedFilters();
  mockFetchFilterValue.mockResolvedValue({
    [liveCountryMask.id]: liveCountryMask,
  });
  mockGetUrlParam.mockImplementation((param: { name: string }) =>
    param.name === 'native_filters_key' ? 'abc123' : null,
  );
  const store = renderPersistingDashboard();
  await waitForHydration();

  // Later state updates (defaults, scope recalculation) are not viewer choices.
  act(() => {
    store.dispatch(
      updateDataMask(liveCountryMask.id, {
        ...liveCountryMask,
        ownState: { touched: true },
      }),
    );
  });
  expect(savedFilterValue()).toEqual({
    [savedCountryMask.id]: savedCountryMask,
  });

  // Once the viewer changes a filter, their choice is saved.
  viewerChangesAFilter();
  await waitFor(() => {
    expect(savedFilterValue()?.[liveCountryMask.id].filterState).toEqual({
      value: ['DE'],
    });
  });
});

test('a version preview never saves its filters, even after it closes', async () => {
  const store = renderPersistingDashboard();
  await waitForHydration();
  viewerChangesAFilter();
  await waitFor(() => expect(savedFilterValue()).not.toBeNull());
  const savedBeforePreview = savedFilterValue();

  act(() => {
    store.dispatch(openVersionHistoryPanel('dashboard'));
    store.dispatch(
      setVersionPreview({
        entityUuid: 'dashboard-uuid',
        versionUuid: 'v1',
        transactionId: 1,
        headline: 'Earlier version',
        issuedAt: '2026-01-01T00:00:00',
      }),
    );
  });
  const previewMask: DataMask = {
    ...liveCountryMask,
    filterState: { value: ['US'] },
  };
  act(() => {
    store.dispatch(updateDataMask(liveCountryMask.id, previewMask));
  });
  // A change made inside the preview doesn't count as the viewer's choice.
  viewerChangesAFilter();
  expect(savedFilterValue()).toEqual(savedBeforePreview);

  // Closing the preview restores the live state over several renders; none
  // of it is saved until the viewer changes a filter again.
  act(() => {
    store.dispatch(closeVersionHistoryPanel());
  });
  act(() => {
    store.dispatch(updateDataMask(liveCountryMask.id, previewMask));
  });
  expect(savedFilterValue()).toEqual(savedBeforePreview);

  viewerChangesAFilter();
  await waitFor(() => {
    expect(savedFilterValue()?.[liveCountryMask.id].filterState).toEqual({
      value: ['US'],
    });
  });
});

const SAVED_VIEW_ID = '33333333-3333-3333-3333-333333333333';
const savedViewMask = {
  'NATIVE_FILTER-region': {
    id: 'NATIVE_FILTER-region',
    filterState: { value: ['APAC'] },
    extraFormData: { filters: [{ col: 'region', op: 'IN', val: ['APAC'] }] },
  },
};
const defaultSavedView = {
  id: SAVED_VIEW_ID,
  name: 'APAC weekly',
  is_default: true,
  data_mask: savedViewMask,
  filter_names: {},
  changed_on: null,
};

const mockSavedViewsApi = (views = [defaultSavedView]) =>
  jest.spyOn(SupersetClient, 'get').mockImplementation((async ({
    endpoint,
  }: {
    endpoint: string;
  }) => {
    if (endpoint.endsWith(`/saved_views/${SAVED_VIEW_ID}/resolved`)) {
      return {
        json: {
          result: {
            view: defaultSavedView,
            data_mask: savedViewMask,
            skipped: [],
          },
        },
      };
    }
    if (endpoint.endsWith('/saved_views/')) {
      return { json: { result: views, count: views.length, max_count: 25 } };
    }
    throw new Error(`Unexpected request ${endpoint}`);
  }) as unknown as typeof SupersetClient.get);

const regionFilter = {
  id: 'NATIVE_FILTER-region',
  type: 'NATIVE_FILTER',
  filterType: 'filter_select',
  name: 'Region',
  targets: [{ datasetId: 1, column: { name: 'region' } }],
  defaultDataMask: {},
  controlValues: {},
  cascadeParentIds: [],
  scope: { rootPath: ['ROOT_ID'], excluded: [] },
};

const signedInStore = (
  filters: Record<string, unknown> = { [regionFilter.id]: regionFilter },
) =>
  createStore(
    {
      user: {
        userId: 1,
        roles: {
          Viewer: [
            ['can_read', 'DashboardSavedView'],
            ['can_write', 'DashboardSavedView'],
          ],
        },
      },
      dashboardInfo: { id: 1, metadata: {} },
      dashboardState: { sliceIds: [] },
      nativeFilters: { filters },
      dataMask: {},
    },
    reducerIndex,
  );

const dashboardPage = () => (
  <Suspense fallback="loading">
    <DashboardPage idOrSlug="1" />
  </Suspense>
);

const renderSignedIn = (store = signedInStore()) => {
  render(dashboardPage(), { useRedux: true, useRouter: true, store });
  return store;
};

/**
 * Render while the dashboard's charts are still loading, as on a real page
 * load, and return a callback that finishes loading them.
 */
const renderSignedInBeforeChartsLoad = (store = signedInStore()) => {
  mockUseDashboardCharts.mockReturnValue({ result: undefined, error: null });
  const { rerender } = render(dashboardPage(), {
    useRedux: true,
    useRouter: true,
    store,
  });
  return {
    store,
    finishLoading: () => {
      mockUseDashboardCharts.mockReturnValue({ result: [], error: null });
      rerender(dashboardPage());
    },
  };
};

const savedViewsListRequested = (get: jest.SpyInstance) =>
  get.mock.calls.some(([{ endpoint }]) => endpoint.endsWith('/saved_views/'));

test('a default view known before the dashboard loads is used for hydration', async () => {
  window.featureFlags = { DASHBOARD_SAVED_VIEWS: true };
  const get = mockSavedViewsApi();
  const { store, finishLoading } = renderSignedInBeforeChartsLoad();
  await waitFor(() => expect(savedViewsListRequested(get)).toBe(true));
  // The list request starts while the dashboard is still loading.
  expect(hydrateDashboard).not.toHaveBeenCalled();
  await act(async () => {});
  finishLoading();

  await waitFor(() => {
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({ dataMask: savedViewMask }),
    );
  });
  expect(
    (store.getState() as unknown as RootState).dashboardSavedViews,
  ).toEqual(
    expect.objectContaining({
      activeViewId: SAVED_VIEW_ID,
      openedWithDefault: true,
      partialApply: null,
    }),
  );
  window.featureFlags = {};
});

test('a link with filter state never applies the default saved view', async () => {
  window.featureFlags = { DASHBOARD_SAVED_VIEWS: true };
  const get = mockSavedViewsApi();
  const permalinkMask = {
    'NATIVE_FILTER-region': {
      id: 'NATIVE_FILTER-region',
      filterState: { value: ['EMEA'] },
    },
  };
  mockFetchPermalinkValue.mockResolvedValue({
    state: { dataMask: permalinkMask },
  });
  mockGetUrlParam.mockImplementation((param: { name: string }) =>
    param.name === 'permalink_key' ? 'perma' : null,
  );
  const store = renderSignedIn();

  await waitFor(() => {
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({ dataMask: permalinkMask }),
    );
  });
  expect(get).not.toHaveBeenCalledWith(
    expect.objectContaining({
      endpoint: expect.stringContaining('saved_views'),
    }),
  );
  expect(
    (store.getState() as unknown as RootState).dashboardSavedViews
      ?.activeViewId,
  ).toBeNull();
  window.featureFlags = {};
});

test('report captures never apply a personal default view', async () => {
  window.featureFlags = { DASHBOARD_SAVED_VIEWS: true };
  const get = mockSavedViewsApi();
  mockGetUrlParam.mockImplementation((param: { name: string }) =>
    param.name === 'standalone' ? 3 : null,
  );
  renderSignedIn();

  await waitFor(() => {
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({ dataMask: {} }),
    );
  });
  expect(get).not.toHaveBeenCalled();
  window.featureFlags = {};
});

test('the default saved view is not looked up when the feature is off', async () => {
  const get = mockSavedViewsApi();
  renderSignedIn();

  await waitFor(() => {
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({ dataMask: {} }),
    );
  });
  expect(get).not.toHaveBeenCalled();
});

test('the dashboard still opens when the saved views cannot be loaded', async () => {
  window.featureFlags = { DASHBOARD_SAVED_VIEWS: true };
  jest.spyOn(SupersetClient, 'get').mockRejectedValue(new Error('unavailable'));
  renderSignedIn();

  await waitFor(() => {
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({ dataMask: {} }),
    );
  });
  window.featureFlags = {};
});

test('hydrates the stored default before resolution finishes and reports skipped selections later', async () => {
  window.featureFlags = { DASHBOARD_SAVED_VIEWS: true };
  let finishResolution: (value: unknown) => void = () => {};
  const resolution = new Promise(resolve => {
    finishResolution = resolve;
  });
  const get = jest.spyOn(SupersetClient, 'get').mockImplementation((async ({
    endpoint,
  }: {
    endpoint: string;
  }) => {
    if (endpoint.endsWith('/resolved')) return resolution;
    return { json: { result: [defaultSavedView], max_count: 25 } };
  }) as unknown as typeof SupersetClient.get);
  // Hydration is mocked, so no filter exists that the stored view could differ from.
  const { store, finishLoading } = renderSignedInBeforeChartsLoad(
    signedInStore({}),
  );
  await waitFor(() => expect(savedViewsListRequested(get)).toBe(true));
  await act(async () => {});
  finishLoading();
  await waitFor(() =>
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({ dataMask: savedViewMask }),
    ),
  );
  const skipped = [
    {
      filter_id: 'NATIVE_FILTER-region',
      filter_name: 'Region',
      reason: 'values_missing',
      values: ['APAC'],
    },
  ];
  finishResolution({
    json: { result: { view: defaultSavedView, data_mask: {}, skipped } },
  });
  await waitFor(() =>
    expect(
      (store.getState() as unknown as RootState).dashboardSavedViews
        ?.partialApply?.skipped,
    ).toEqual(skipped),
  );
  expect(hydrateDashboard).toHaveBeenCalledTimes(1);
  window.featureFlags = {};
});

test('hydration never waits for the saved views list and applies the default afterwards', async () => {
  window.featureFlags = { DASHBOARD_SAVED_VIEWS: true };
  let finishList: (value: unknown) => void = () => {};
  const list = new Promise(resolve => {
    finishList = resolve;
  });
  const get = jest.spyOn(SupersetClient, 'get').mockImplementation((async ({
    endpoint,
  }: {
    endpoint: string;
  }) => {
    if (endpoint.endsWith('/resolved')) {
      return {
        json: {
          result: {
            view: defaultSavedView,
            data_mask: savedViewMask,
            skipped: [],
          },
        },
      };
    }
    return list;
  }) as unknown as typeof SupersetClient.get);
  const store = renderSignedIn();

  // The list request is still pending: the dashboard hydrates anyway.
  await waitFor(() =>
    expect(hydrateDashboard).toHaveBeenCalledWith(
      expect.objectContaining({ dataMask: {} }),
    ),
  );
  expect(savedViewsListRequested(get)).toBe(true);
  const state = () => store.getState() as unknown as RootState;
  expect(state().dashboardSavedViews?.activeViewId ?? null).toBeNull();

  await act(async () => {
    finishList({ json: { result: [defaultSavedView], max_count: 25 } });
  });

  await waitFor(() =>
    expect(state().dashboardSavedViews).toEqual(
      expect.objectContaining({
        activeViewId: SAVED_VIEW_ID,
        openedWithDefault: true,
        loaded: true,
      }),
    ),
  );
  expect(state().dataMask['NATIVE_FILTER-region']?.filterState?.value).toEqual([
    'APAC',
  ]);
  // The background check reads cached values; it never asks for a refresh.
  expect(get).toHaveBeenCalledWith(
    expect.objectContaining({
      endpoint: expect.stringMatching(/\/resolved$/),
    }),
  );
  expect(hydrateDashboard).toHaveBeenCalledTimes(1);
  window.featureFlags = {};
});

test('a default view that arrives after the viewer changed filters is not applied', async () => {
  window.featureFlags = { DASHBOARD_SAVED_VIEWS: true };
  let finishList: (value: unknown) => void = () => {};
  const list = new Promise(resolve => {
    finishList = resolve;
  });
  jest
    .spyOn(SupersetClient, 'get')
    .mockImplementation(
      (async () => list) as unknown as typeof SupersetClient.get,
    );
  const store = renderSignedIn();
  await waitFor(() => expect(hydrateDashboard).toHaveBeenCalled());

  act(() => releaseFilterKeyPublish());
  await act(async () => {
    finishList({ json: { result: [defaultSavedView], max_count: 25 } });
  });

  const state = () => store.getState() as unknown as RootState;
  await waitFor(() => expect(state().dashboardSavedViews?.loaded).toBe(true));
  expect(state().dashboardSavedViews?.activeViewId).toBeNull();
  expect(state().dataMask['NATIVE_FILTER-region']).toBeUndefined();
  window.featureFlags = {};
});

const timeFilterConfig = {
  id: 'NATIVE_FILTER-time',
  type: 'NATIVE_FILTER',
  name: 'Time range',
  filterType: 'filter_time',
  targets: [{}],
  defaultDataMask: {
    filterState: { value: 'Last year' },
    extraFormData: { time_range: 'Last year' },
  },
};
const timeMask = (value: string) => ({
  id: timeFilterConfig.id,
  filterState: { value },
  extraFormData: { time_range: value },
});
const hydratedLinkTimeFilters = () =>
  (hydrateDashboard as jest.Mock).mock.calls.at(-1)[0].linkTimeFilters;
const withTimeFilter = { filters: [timeFilterConfig, countryFilterConfig] };
const withUrlParam = (name: string, value: unknown) =>
  mockGetUrlParam.mockImplementation((param: { name: string }) =>
    param.name === name ? value : null,
  );

test("the app's own filter key holding the Time Range filter's default names no link", async () => {
  mockFetchFilterValue.mockResolvedValue({
    [timeFilterConfig.id]: timeMask('Last year'),
    [liveCountryMask.id]: liveCountryMask,
  });
  withUrlParam('native_filters_key', 'abc123');
  renderPersistingDashboard(withTimeFilter);

  await waitForHydration();
  expect(hydratedLinkTimeFilters()).toEqual({});
});

test.each([
  ['native_filters_key', 'abc123'],
  ['permalink_key', 'perma'],
])(
  'a %s that sets the Time Range filter away from its default names it',
  async (name, key) => {
    const linkMask = { [timeFilterConfig.id]: timeMask('Last week') };
    mockFetchFilterValue.mockResolvedValue(linkMask);
    mockFetchPermalinkValue.mockResolvedValue({
      state: { dataMask: linkMask },
    });
    withUrlParam(name, key);
    renderPersistingDashboard(withTimeFilter);

    await waitForHydration();
    expect(hydratedLinkTimeFilters()).toEqual({
      [timeFilterConfig.id]: 'Last week',
    });
  },
);

test('URL native_filters that set the Time Range filter name it', async () => {
  withUrlParam('native_filters', {
    [timeFilterConfig.id]: timeMask('Last week'),
  });
  renderPersistingDashboard(withTimeFilter);

  await waitForHydration();
  expect(hydratedLinkTimeFilters()).toEqual({
    [timeFilterConfig.id]: 'Last week',
  });
});

test('a Rison link that sets only another filter names no Time Range filter', async () => {
  window.history.replaceState({}, '', '/?f=(country:US)');
  renderPersistingDashboard(withTimeFilter);

  await waitForHydration();
  expect(hydratedDataMask()[liveCountryMask.id]).toBeDefined();
  expect(hydratedLinkTimeFilters()).toEqual({});
});

test('a failed link names no Time Range filter; Try again names the one it sets', async () => {
  mockFetchPermalinkValue
    .mockRejectedValueOnce(new Error('network'))
    .mockRejectedValueOnce(new Error('network'))
    .mockResolvedValue({
      state: { dataMask: { [timeFilterConfig.id]: timeMask('Last week') } },
    });
  withUrlParam('permalink_key', 'perma');
  renderPersistingDashboard(withTimeFilter);

  await screen.findByText(FAILED_BANNER);
  expect(hydratedLinkTimeFilters()).toEqual({});
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }));

  await waitFor(() =>
    expect(hydratedLinkTimeFilters()).toEqual({
      [timeFilterConfig.id]: 'Last week',
    }),
  );
});

const urlParamsOnlyPermalink = {
  state: {
    urlParams: [['native_filters', `(${timeFilterConfig.id}:'Last week')`]],
  },
};

test.each([
  ['on', { TIME_RANGE_LIMITS: true }],
  ['off', {}],
])(
  'a permalink holding only URL params hydrates without filter state, limits flag %s',
  async (_, flags) => {
    window.featureFlags = flags;
    jest
      .spyOn(SupersetClient, 'get')
      .mockResolvedValue({ json: { result: {} } } as never);
    try {
      mockFetchPermalinkValue.mockResolvedValue(urlParamsOnlyPermalink);
      withUrlParam('permalink_key', 'perma');
      renderPersistingDashboard(withTimeFilter);

      await waitForHydration();
      expect(hydratedDataMask()).toBeUndefined();
      expect(hydratedLinkTimeFilters()).toEqual({});
    } finally {
      window.featureFlags = {};
    }
  },
);

test('Try again on a permalink holding only URL params hydrates it', async () => {
  mockFetchPermalinkValue
    .mockRejectedValueOnce(new Error('network'))
    .mockRejectedValueOnce(new Error('network'))
    .mockResolvedValue(urlParamsOnlyPermalink);
  withUrlParam('permalink_key', 'perma');
  renderPersistingDashboard(withTimeFilter);

  await screen.findByText(FAILED_BANNER);
  const hydrations = (hydrateDashboard as jest.Mock).mock.calls.length;
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }));

  await waitFor(() =>
    expect((hydrateDashboard as jest.Mock).mock.calls.length).toBe(
      hydrations + 1,
    ),
  );
  expect(hydratedDataMask()).toBeUndefined();
  expect(hydratedLinkTimeFilters()).toEqual({});
  expect(screen.queryByText(FAILED_BANNER)).not.toBeInTheDocument();
});

test('Rison filters apply over a permalink holding only URL params', async () => {
  mockFetchPermalinkValue.mockResolvedValue(urlParamsOnlyPermalink);
  withUrlParam('permalink_key', 'perma');
  window.history.replaceState({}, '', '/?permalink_key=perma&f=(country:US)');
  renderPersistingDashboard(withTimeFilter);

  await waitForHydration();
  expect(hydratedDataMask()[liveCountryMask.id]).toBeDefined();
  expect(hydratedLinkTimeFilters()).toEqual({});
});

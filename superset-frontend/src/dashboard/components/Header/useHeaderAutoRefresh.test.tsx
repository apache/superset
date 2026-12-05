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
import { renderHook, act } from '@testing-library/react';
import { Provider } from 'react-redux';
import { combineReducers, createStore } from 'redux';
import { ReactNode } from 'react';
import {
  LOG_ACTIONS_FORCE_REFRESH_DASHBOARD,
  LOG_ACTIONS_PERIODIC_RENDER_DASHBOARD,
} from 'src/logger/LogUtils';
import dashboardStateReducer from 'src/dashboard/reducers/dashboardState';
import {
  onRefresh,
  onFiltersRefresh,
} from 'src/dashboard/actions/dashboardState';
import { refreshChart } from 'src/components/Chart/chartAction';
import { setAutoRefreshPausedByTab } from 'src/dashboard/actions/autoRefresh';
import { selectEffectiveRefreshStatus } from 'src/dashboard/hooks/useRealTimeDashboard';
import { AutoRefreshStatus } from 'src/dashboard/types/autoRefresh';
import { useHeaderAutoRefresh } from './useHeaderAutoRefresh';

jest.mock('src/components/Chart/chartAction', () => ({
  refreshChart: jest.fn(() => () => Promise.resolve()),
}));

const mockStartAutoRefresh = jest.fn();
const mockEndAutoRefresh = jest.fn();
const mockSetRefreshInFlight = jest.fn();
const mockRemoveAutoRefreshChart = jest.fn();
const mockRecordSuccess = jest.fn();
const mockRecordError = jest.fn();
let mockIsPaused = false;

jest.mock('src/dashboard/contexts/AutoRefreshContext', () => ({
  useAutoRefreshContext: () => ({
    startAutoRefresh: mockStartAutoRefresh,
    removeAutoRefreshChart: mockRemoveAutoRefreshChart,
    endAutoRefresh: mockEndAutoRefresh,
    setRefreshInFlight: mockSetRefreshInFlight,
  }),
}));

let mockUseRealDashboardState = false;

jest.mock('src/dashboard/hooks/useRealTimeDashboard', () => {
  const actual = jest.requireActual<
    typeof import('src/dashboard/hooks/useRealTimeDashboard')
  >('src/dashboard/hooks/useRealTimeDashboard');
  return {
    ...actual,
    useRealTimeDashboard: () =>
      mockUseRealDashboardState
        ? actual.useRealTimeDashboard()
        : {
            isPaused: mockIsPaused,
            setStatus: jest.fn(),
            setPaused: jest.fn(),
            setPausedByTab: jest.fn(),
            recordSuccess: mockRecordSuccess,
            recordError: mockRecordError,
            setFetchStartTime: jest.fn(),
            autoRefreshPauseOnInactiveTab: false,
            setPauseOnInactiveTab: jest.fn(),
          },
  };
});

const mockUseAutoRefreshTabPause = jest.fn();
jest.mock('src/dashboard/hooks/useAutoRefreshTabPause', () => ({
  useAutoRefreshTabPause: (...args: unknown[]) =>
    mockUseAutoRefreshTabPause(...args),
}));

afterEach(() => {
  jest.useRealTimers();
  mockIsPaused = false;
  mockUseRealDashboardState = false;
});

const createWrapper = (conf: Record<string, unknown> = {}) => {
  const store = createStore(() => ({
    charts: {
      1: { latestQueryFormData: { datasource: '1__table' } },
      2: { latestQueryFormData: { datasource: '2__table' } },
      // A chart on a tab that has never been visited has no query data yet.
      3: { latestQueryFormData: {} },
    },
    dashboardInfo: {
      common: { conf },
    },
  }));
  return ({ children }: { children: ReactNode }) => (
    <Provider store={store}>{children}</Provider>
  );
};

const renderHeaderAutoRefresh = (
  conf: Record<string, unknown> = {},
  overrides = {},
) => {
  const props = {
    chartIds: [1, 2],
    dashboardId: 100,
    refreshFrequency: 0,
    timedRefreshImmuneSlices: [],
    isLoading: false,
    onRefresh: jest.fn().mockResolvedValue(undefined),
    setRefreshFrequency: jest.fn(),
    logEvent: jest.fn(),
    ...overrides,
  };
  const { result } = renderHook(() => useHeaderAutoRefresh(props), {
    wrapper: createWrapper(conf),
  });
  return { result, props };
};

test('forceRefresh passes the default stagger interval (5000ms) when no config is provided', async () => {
  const { result, props } = renderHeaderAutoRefresh();

  await act(async () => {
    await result.current.forceRefresh();
  });

  expect(props.onRefresh).toHaveBeenCalledTimes(1);
  // onRefresh signature: (chartIds, force, interval, dashboardId, skipFiltersRefresh?)
  const [chartIds, force, interval, dashboardId] =
    props.onRefresh.mock.calls[0];
  expect(chartIds).toEqual([1, 2]);
  expect(force).toBe(true);
  expect(interval).toBe(5000);
  expect(dashboardId).toBe(100);
});

test('forceRefresh uses the server config value when one is provided', async () => {
  const { result, props } = renderHeaderAutoRefresh({
    SUPERSET_DASHBOARD_MANUAL_REFRESH_STAGGER_MS: 12000,
  });

  await act(async () => {
    await result.current.forceRefresh();
  });

  const [, , interval] = props.onRefresh.mock.calls[0];
  expect(interval).toBe(12000);
  expect(props.logEvent).toHaveBeenCalledWith(
    LOG_ACTIONS_FORCE_REFRESH_DASHBOARD,
    expect.objectContaining({ interval: 12000 }),
  );
});

test('forceRefresh keeps the older unstaggered behavior when the config value is 0', async () => {
  const { result, props } = renderHeaderAutoRefresh({
    SUPERSET_DASHBOARD_MANUAL_REFRESH_STAGGER_MS: 0,
  });

  await act(async () => {
    await result.current.forceRefresh();
  });

  const [, , interval] = props.onRefresh.mock.calls[0];
  expect(interval).toBe(0);
  expect(props.logEvent).toHaveBeenCalledWith(
    LOG_ACTIONS_FORCE_REFRESH_DASHBOARD,
    expect.objectContaining({ interval: 0 }),
  );
});

test('forceRefresh normalizes a negative config value to 0 (unstaggered)', async () => {
  const { result, props } = renderHeaderAutoRefresh({
    SUPERSET_DASHBOARD_MANUAL_REFRESH_STAGGER_MS: -1000,
  });

  await act(async () => {
    await result.current.forceRefresh();
  });

  const [, , interval] = props.onRefresh.mock.calls[0];
  expect(interval).toBe(0);
  expect(props.logEvent).toHaveBeenCalledWith(
    LOG_ACTIONS_FORCE_REFRESH_DASHBOARD,
    expect.objectContaining({ interval: 0 }),
  );
});

test('a silent refresh reports only the affected chart ids to startAutoRefresh, not the whole dashboard', async () => {
  mockStartAutoRefresh.mockClear();
  mockUseAutoRefreshTabPause.mockClear();
  const { props } = renderHeaderAutoRefresh(
    {},
    { chartIds: [1, 2], timedRefreshImmuneSlices: [2] },
  );

  const { onRefresh: handleTabVisibilityRefresh } =
    mockUseAutoRefreshTabPause.mock.calls[0][0];

  await act(async () => {
    await handleTabVisibilityRefresh();
  });

  expect(props.onRefresh).toHaveBeenCalledTimes(1);
  expect(mockStartAutoRefresh).toHaveBeenCalledWith([1]);
  expect(mockStartAutoRefresh).not.toHaveBeenCalledWith([1, 2]);
});

test('a silent refresh excludes charts with no previous query data from both startAutoRefresh and onRefresh', async () => {
  mockStartAutoRefresh.mockClear();
  mockUseAutoRefreshTabPause.mockClear();
  const { props } = renderHeaderAutoRefresh(
    {},
    { chartIds: [1, 2, 3], timedRefreshImmuneSlices: [2] },
  );

  const { onRefresh: handleTabVisibilityRefresh } =
    mockUseAutoRefreshTabPause.mock.calls[0][0];

  await act(async () => {
    await handleTabVisibilityRefresh();
  });

  expect(mockStartAutoRefresh).toHaveBeenCalledTimes(1);
  expect(mockStartAutoRefresh).toHaveBeenCalledWith([1]);
  expect(props.onRefresh).toHaveBeenCalledTimes(1);
  const [refreshedChartIds] = props.onRefresh.mock.calls[0];
  expect(refreshedChartIds).toEqual([1]);
});

type SetLoadingAction = { type: 'SET_LOADING'; chartIds: number[] };

const chartWithQuery = (chartId: number, loading: boolean) => ({
  latestQueryFormData: { datasource: `${chartId}__table` },
  chartUpdateStartTime: loading ? Date.now() : 1,
  chartUpdateEndTime: loading ? null : 2,
});

const buildChartsState = (loadingChartIds: number[]) => ({
  charts: {
    1: chartWithQuery(1, loadingChartIds.includes(1)),
    2: chartWithQuery(2, loadingChartIds.includes(2)),
  },
  dashboardInfo: {},
});

const createChartsStore = (loadingChartIds: number[]) =>
  createStore(
    (
      state: ReturnType<typeof buildChartsState> | undefined,
      action: SetLoadingAction | { type: string },
    ) => {
      if (action.type === 'SET_LOADING') {
        return buildChartsState((action as SetLoadingAction).chartIds);
      }
      return state ?? buildChartsState(loadingChartIds);
    },
  );

const renderWithChartsStore = (
  loadingChartIds: number[],
  overrides: Record<string, unknown> = {},
) => {
  const store = createChartsStore(loadingChartIds);
  const props = {
    chartIds: [1, 2],
    dashboardId: 100,
    refreshFrequency: 0,
    timedRefreshImmuneSlices: [],
    isLoading: loadingChartIds.length > 0,
    onRefresh: jest.fn().mockResolvedValue(undefined),
    setRefreshFrequency: jest.fn(),
    logEvent: jest.fn(),
    ...overrides,
  };
  const { result } = renderHook(() => useHeaderAutoRefresh(props), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <Provider store={store}>{children}</Provider>
    ),
  });
  const setLoading = (chartIds: number[]) =>
    act(() => {
      store.dispatch({ type: 'SET_LOADING', chartIds });
    });
  return { result, props, setLoading };
};

const advance = (ms: number) =>
  act(async () => {
    await jest.advanceTimersByTimeAsync(ms);
  });

const refreshedChartIds = (onRefresh: jest.Mock) =>
  onRefresh.mock.calls.map(([chartIds]) => chartIds);

test('a periodic tick skips a chart that is still loading and refreshes the others', async () => {
  jest.useFakeTimers();
  const { props } = renderWithChartsStore([2], { refreshFrequency: 10 });

  await advance(10000);

  expect(refreshedChartIds(props.onRefresh)).toEqual([[1]]);
  expect(props.logEvent).toHaveBeenCalledWith(
    LOG_ACTIONS_PERIODIC_RENDER_DASHBOARD,
    { interval: 10000, chartCount: 1 },
  );
});

test('a periodic tick refreshes a chart that has been loading for longer than the skip cap', async () => {
  jest.useFakeTimers();
  const store = createStore(() => ({
    charts: {
      1: {
        latestQueryFormData: { datasource: '1__table' },
        chartUpdateStartTime: Date.now() - 61000,
        chartUpdateEndTime: null,
      },
      2: {
        latestQueryFormData: { datasource: '2__table' },
        chartUpdateStartTime: Date.now(),
        chartUpdateEndTime: null,
      },
    },
    dashboardInfo: { common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } } },
    dashboardState: { refreshFrequency: 10 },
  }));
  const onRefresh = jest.fn().mockResolvedValue(undefined);
  renderHook(
    () =>
      useHeaderAutoRefresh({
        chartIds: [1, 2],
        dashboardId: 100,
        refreshFrequency: 10,
        timedRefreshImmuneSlices: [],
        isLoading: true,
        onRefresh,
        setRefreshFrequency: jest.fn(),
        logEvent: jest.fn(),
      }),
    {
      wrapper: ({ children }: { children: ReactNode }) => (
        <Provider store={store}>{children}</Provider>
      ),
    },
  );

  await advance(10000);

  expect(refreshedChartIds(onRefresh)).toEqual([[1]]);
});

test('a periodic tick asks onRefresh to skip charts that start loading during the stagger', async () => {
  jest.useFakeTimers();
  const { props } = renderWithChartsStore([], { refreshFrequency: 10 });

  await advance(10000);

  const [chartIds, , interval, , , , onSkipLoadingChart] =
    props.onRefresh.mock.calls[0];
  expect(chartIds).toEqual([1, 2]);
  expect(interval).toBe(2000);
  expect(onSkipLoadingChart).toEqual(expect.any(Function));
});

test('a chart skipped during the stagger is dropped from the auto-refresh round', async () => {
  jest.useFakeTimers();
  mockStartAutoRefresh.mockClear();
  mockRemoveAutoRefreshChart.mockClear();
  mockRecordSuccess.mockClear();
  mockRecordError.mockClear();
  const store = createStore(() => ({
    charts: {
      1: {
        latestQueryFormData: { datasource: '1__table' },
        chartUpdateStartTime: 1,
        chartUpdateEndTime: 2,
        chartStatus: 'rendered',
      },
      2: {
        latestQueryFormData: { datasource: '2__table' },
        chartUpdateStartTime: 1,
        chartUpdateEndTime: 2,
        chartStatus: 'failed',
        chartAlert: 'filter query failed',
      },
    },
    dashboardInfo: {},
  }));
  const onRefresh = jest.fn(
    (
      _chartIds: number[],
      _force: boolean,
      _interval: number,
      _dashboardId: number,
      _skipFiltersRefresh?: boolean,
      _isLazyLoad?: boolean,
      onSkipLoadingChart?: (chartId: number) => void,
    ) => {
      onSkipLoadingChart?.(2);
      return Promise.resolve();
    },
  );
  renderHook(
    () =>
      useHeaderAutoRefresh({
        chartIds: [1, 2],
        dashboardId: 100,
        refreshFrequency: 10,
        timedRefreshImmuneSlices: [],
        isLoading: false,
        onRefresh,
        setRefreshFrequency: jest.fn(),
        logEvent: jest.fn(),
      }),
    {
      wrapper: ({ children }: { children: ReactNode }) => (
        <Provider store={store}>{children}</Provider>
      ),
    },
  );

  await advance(10000);

  expect(mockStartAutoRefresh).toHaveBeenCalledWith([1, 2]);
  expect(mockRemoveAutoRefreshChart).toHaveBeenCalledWith(2);
  expect(mockRecordError).not.toHaveBeenCalled();
  expect(mockRecordSuccess).toHaveBeenCalledTimes(1);
});

test('the tick after a skipped chart finished loading refreshes it', async () => {
  jest.useFakeTimers();
  const { props, setLoading } = renderWithChartsStore([2], {
    refreshFrequency: 10,
  });

  await advance(10000);
  setLoading([]);
  await advance(10100);

  expect(refreshedChartIds(props.onRefresh)).toEqual([[1], [1, 2]]);
});

test('a tick with every chart loading refreshes nothing and the next tick still runs', async () => {
  jest.useFakeTimers();
  mockStartAutoRefresh.mockClear();
  const { props, setLoading } = renderWithChartsStore([1, 2], {
    refreshFrequency: 10,
  });

  await advance(10000);
  expect(props.onRefresh).not.toHaveBeenCalled();
  expect(props.logEvent).not.toHaveBeenCalled();
  expect(mockStartAutoRefresh).not.toHaveBeenCalled();

  setLoading([]);
  await advance(10000);

  expect(refreshedChartIds(props.onRefresh)).toEqual([[1, 2]]);
});

test('the browser-tab visibility refresh skips a loading chart and refreshes the others', async () => {
  mockUseAutoRefreshTabPause.mockClear();
  const { props } = renderWithChartsStore([2]);

  const { onRefresh: handleTabVisibilityRefresh } =
    mockUseAutoRefreshTabPause.mock.calls[0][0];
  await act(async () => {
    await handleTabVisibilityRefresh();
  });

  expect(refreshedChartIds(props.onRefresh)).toEqual([[1]]);
});

test('resuming a paused auto-refresh skips a loading chart', async () => {
  mockIsPaused = true;
  const { result, props } = renderWithChartsStore([2]);

  await act(async () => {
    result.current.handlePauseToggle();
  });

  expect(refreshedChartIds(props.onRefresh)).toEqual([[1]]);
});

test('a manual dashboard refresh does not apply the loading-chart filter', async () => {
  const { result, props } = renderWithChartsStore([2], { isLoading: false });

  await act(async () => {
    await result.current.forceRefresh();
  });

  expect(refreshedChartIds(props.onRefresh)).toEqual([[1, 2]]);
  expect(props.onRefresh.mock.calls[0][6]).toBeUndefined();
});

const renderPausedWithEveryChartLoading = (pause: {
  autoRefreshPaused: boolean;
  autoRefreshPausedByTab: boolean;
}) => {
  mockUseRealDashboardState = true;
  const store = createStore(
    combineReducers({
      dashboardState: dashboardStateReducer,
      charts: (state = buildChartsState([1, 2]).charts) => state,
      dashboardInfo: (state = {}) => state,
    }),
    {
      dashboardState: {
        refreshFrequency: 10,
        autoRefreshStatus: AutoRefreshStatus.Paused,
        ...pause,
      },
    },
  );
  mockUseAutoRefreshTabPause.mockClear();
  const onRefresh = jest.fn().mockResolvedValue(undefined);
  const { result } = renderHook(
    () =>
      useHeaderAutoRefresh({
        chartIds: [1, 2],
        dashboardId: 100,
        refreshFrequency: 10,
        timedRefreshImmuneSlices: [],
        isLoading: true,
        onRefresh,
        setRefreshFrequency: jest.fn(),
        logEvent: jest.fn(),
      }),
    {
      wrapper: ({ children }: { children: ReactNode }) => (
        <Provider store={store}>{children}</Provider>
      ),
    },
  );
  const effectiveStatus = () => {
    const {
      refreshFrequency,
      autoRefreshPaused,
      autoRefreshPausedByTab,
      autoRefreshStatus,
      refreshErrorCount,
    } = store.getState().dashboardState;
    return selectEffectiveRefreshStatus({
      dashboardState: {
        refreshFrequency,
        autoRefreshPaused,
        autoRefreshPausedByTab,
        autoRefreshStatus,
        refreshErrorCount,
      },
    });
  };
  return { result, store, onRefresh, effectiveStatus };
};

test('resuming while every chart is loading clears the paused status', async () => {
  const { result, onRefresh, effectiveStatus } =
    renderPausedWithEveryChartLoading({
      autoRefreshPaused: true,
      autoRefreshPausedByTab: false,
    });

  await act(async () => {
    result.current.handlePauseToggle();
  });

  expect(onRefresh).not.toHaveBeenCalled();
  expect(effectiveStatus()).not.toBe(AutoRefreshStatus.Paused);
});

test('coming back to the browser tab while every chart is loading clears the paused status', async () => {
  const { store, onRefresh, effectiveStatus } =
    renderPausedWithEveryChartLoading({
      autoRefreshPaused: false,
      autoRefreshPausedByTab: true,
    });
  const { onRefresh: handleTabVisibilityRefresh } =
    mockUseAutoRefreshTabPause.mock.calls[0][0];

  await act(async () => {
    store.dispatch(setAutoRefreshPausedByTab(false));
    await handleTabVisibilityRefresh();
  });

  expect(onRefresh).not.toHaveBeenCalled();
  expect(effectiveStatus()).not.toBe(AutoRefreshStatus.Paused);
});

test.each([
  ['force', true],
  ['fetch', false],
])(
  'auto-refresh refreshes native filter options in %s mode',
  async (autoRefreshMode, force) => {
    jest.useFakeTimers();
    const dispatch: jest.Mock = jest.fn(action =>
      typeof action === 'function'
        ? action(dispatch, () => ({
            charts: {},
            dashboardInfo: { metadata: { stagger_refresh: false } },
          }))
        : action,
    );
    renderHeaderAutoRefresh(
      {},
      {
        refreshFrequency: 10,
        autoRefreshMode,
        timedRefreshImmuneSlices: [2],
        onRefresh: (...args: Parameters<typeof onRefresh>) =>
          onRefresh(...args)(dispatch),
      },
    );

    try {
      await act(async () => {
        await jest.advanceTimersByTimeAsync(10000);
        await jest.advanceTimersByTimeAsync(1);
      });

      expect(refreshChart).toHaveBeenCalledWith(1, force, 100);
      expect(dispatch).toHaveBeenCalledWith(onFiltersRefresh(force));
    } finally {
      jest.useRealTimers();
    }
  },
);

test('does not refresh charts or native filter options when auto-refresh is off', async () => {
  jest.useFakeTimers();
  const { props } = renderHeaderAutoRefresh();

  try {
    await act(async () => {
      await jest.advanceTimersByTimeAsync(60000);
    });

    expect(props.onRefresh).not.toHaveBeenCalled();
  } finally {
    jest.useRealTimers();
  }
});

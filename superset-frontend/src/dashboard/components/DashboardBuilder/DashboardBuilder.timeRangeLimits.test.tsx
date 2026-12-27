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
// Imported first: loading this before 'spec/helpers/testing-library' or
// '@superset-ui/core' ensures mockAntdWithDesktopBreakpoint is defined
// before anything transitively requires (and thus mocks) 'antd'.
import { mockAntdWithDesktopBreakpoint } from 'spec/helpers/mobileTestUtils';
import fetchMock from 'fetch-mock';
import { isEqual } from 'lodash-es';
import {
  act,
  render,
  within,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import * as dataMaskActions from 'src/dataMask/actions';
import DashboardBuilder from 'src/dashboard/components/DashboardBuilder/DashboardBuilder';
import useStoredSidebarWidth from 'src/components/ResizableSidebar/useStoredSidebarWidth';
import {
  fetchFaveStar,
  setActiveTab,
  setDirectPathToChild,
} from 'src/dashboard/actions/dashboardState';
import { Alert } from '@apache-superset/core/components';
import { ErrorTypeEnum } from '@superset-ui/core';
import {
  chartUpdateFailed,
  chartUpdateStarted,
} from 'src/components/Chart/chartAction';
import {
  fetchTimeRangeLimits,
  setTimeRangeUserApply,
} from 'src/dashboard/actions/timeRangeLimits';
import { DASHBOARD_GRID_ID } from 'src/dashboard/util/constants';
import { dashboardInfoChanged } from 'src/dashboard/actions/dashboardInfo';
import { dashboardLayout as undoableDashboardLayout } from 'spec/fixtures/mockDashboardLayout';
import { storeWithState } from 'spec/fixtures/mockStore';
import mockState from 'spec/fixtures/mockState';
import chartQueries, { sliceId } from 'spec/fixtures/mockChartQueries';
import {
  checkBound,
  checkedRange,
  checkedTimeRanges,
  checkLimit,
  judged,
  limitText,
  lookBackFailure,
  lookForwardFailure,
  mockNamedTimeRangeCheck,
  spanFailure,
  spanLimits,
  unboundedFailure,
  type CheckAnswer,
  type CheckRequest,
} from 'spec/helpers/timeRangeCheck';
import * as useNativeFiltersModule from './state';
import {
  LIMITS_ALERT_TEXT_ID,
  LIMITS_FAILED_TEXT_ID,
} from './TimeRangeLimitsAlert';

fetchMock.get('glob:*/csstemplateasyncmodelview/api/read', {});
fetchMock.put('glob:*/api/v1/dashboard/*', {});
// Add mock for logging endpoint
fetchMock.post('glob:*/log/?*', {});

// Mock useBreakpoint to return desktop breakpoints (prevents mobile rendering)
jest.mock('antd', () => mockAntdWithDesktopBreakpoint());

jest.mock('@apache-superset/core/components', () => {
  const actual = jest.requireActual('@apache-superset/core/components');
  return { ...actual, Alert: jest.fn(actual.Alert) };
});

jest.mock('src/dashboard/actions/dashboardState', () => ({
  ...jest.requireActual('src/dashboard/actions/dashboardState'),
  fetchFaveStar: jest.fn(),
  setActiveTab: jest.fn(),
  setDirectPathToChild: jest.fn(),
}));
jest.mock('src/components/ResizableSidebar/useStoredSidebarWidth');

// mock following dependent components to fix the prop warnings
jest.mock('@superset-ui/core/components/Select/Select', () => {
  const MockSelect = () => <div data-test="mock-select" />;
  MockSelect.displayName = 'MockSelect';
  return MockSelect;
});
jest.mock('@superset-ui/core/components/Select/AsyncSelect', () => {
  const MockAsyncSelect = () => <div data-test="mock-async-select" />;
  MockAsyncSelect.displayName = 'MockAsyncSelect';
  return MockAsyncSelect;
});
jest.mock('@superset-ui/core/components/PageHeaderWithActions', () => {
  const MockPageHeaderWithActions = () => (
    <div data-test="mock-page-header-with-actions" />
  );
  MockPageHeaderWithActions.displayName = 'MockPageHeaderWithActions';
  return {
    PageHeaderWithActions: MockPageHeaderWithActions,
  };
});
jest.mock(
  'src/dashboard/components/nativeFilters/FiltersConfigModal/FiltersConfigModal',
  () => {
    const MockFiltersConfigModal = () => (
      <div data-test="mock-filters-config-modal" />
    );
    MockFiltersConfigModal.displayName = 'MockFiltersConfigModal';
    return MockFiltersConfigModal;
  },
);
jest.mock('src/dashboard/components/BuilderComponentPane', () => {
  const MockBuilderComponentPane = () => (
    <div data-test="mock-builder-component-pane" />
  );
  MockBuilderComponentPane.displayName = 'MockBuilderComponentPane';
  return MockBuilderComponentPane;
});
jest.mock('src/dashboard/components/nativeFilters/FilterBar', () => {
  const MockFilterBar = () => <div data-test="mock-filter-bar" />;
  MockFilterBar.displayName = 'MockFilterBar';
  return MockFilterBar;
});
// Exposes the sticky offset the builder hands to tab bars in the grid.
jest.mock('src/dashboard/containers/DashboardGrid', () => {
  const { useContext } = jest.requireActual('react');
  const { StickyTabsOffsetContext } = jest.requireActual(
    'src/dashboard/components/gridComponents/TabsRenderer/StickyTabsOffsetContext',
  );
  const MockDashboardGrid = () => {
    const stickyTabsOffset = useContext(StickyTabsOffsetContext);
    return (
      <div
        data-test="mock-dashboard-grid"
        data-sticky-tabs-offset={stickyTabsOffset ?? 'none'}
      />
    );
  };
  MockDashboardGrid.displayName = 'MockDashboardGrid';
  return MockDashboardGrid;
});
// The real component renders null, so mock it with a visible marker to let
// tests assert whether DashboardBuilder mounts it.
jest.mock('src/features/versionHistory/DashboardVersionHistory', () => ({
  __esModule: true,
  // Renders a marker inside the column so placement can be asserted; the
  // real component's restore modal portals out, which is irrelevant here.
  default: jest.fn(() => <aside data-test="mock-dashboard-version-history" />),
}));
jest.mock('src/features/versionHistory/VersionHistoryPanel', () => ({
  __esModule: true,
  default: () => <aside data-test="mock-history-panel" />,
}));
jest.mock('src/features/versionHistory/useDashboardVersionPreview', () => ({
  useDashboardVersionPreview: jest.fn(),
}));
jest.mock('src/features/versionHistory/useVersionActions', () => ({
  useVersionActions: () => ({
    requestRestore: jest.fn(),
    openAsNew: jest.fn(),
    restoreModal: null,
  }),
}));
jest.mock('src/features/versionHistory/useVersionActivity', () => ({
  useVersionActivity: () => ({
    records: [],
    timeline: [],
    newestGroup: null,
    currentVersionStatus: 'empty',
    isListCurrent: true,
    count: 0,
    isLoading: false,
    error: null,
    hasMore: false,
    truncated: false,
    loadMore: jest.fn(),
    refresh: jest.fn(),
  }),
}));
jest.mock('src/features/versionHistory/api', () => ({
  ...jest.requireActual('src/features/versionHistory/api'),
  fetchDashboardHydrationData: jest.fn(),
}));
jest.mock('src/dashboard/actions/hydrate', () => ({
  ...jest.requireActual('src/dashboard/actions/hydrate'),
  hydrateDashboard: jest.fn(() => ({ type: 'TEST_HYDRATE_DASHBOARD' })),
}));

jest.mock('src/dashboard/components/Header/HeadlessAutoRefresh', () => {
  const MockHeadlessAutoRefresh = () => (
    <div data-test="mock-headless-auto-refresh" />
  );
  MockHeadlessAutoRefresh.displayName = 'MockHeadlessAutoRefresh';
  return MockHeadlessAutoRefresh;
});
jest.mock('src/hooks/useIsMobile', () => ({
  ...jest.requireActual('src/hooks/useIsMobile'),
  useIsMobile: jest.fn().mockReturnValue(false),
}));
jest.mock('src/dashboard/util/isEmbedded', () => ({
  isEmbedded: jest.fn(() => false),
}));

const LIMITS_DASHBOARD_ID = mockState.dashboardInfo.id;
const LIMITS_GET = `glob:*/api/v1/dashboard/${LIMITS_DASHBOARD_ID}/time_range_limits/`;
const TIME_FILTER = 'NATIVE_FILTER-time';
const NO_RULES = {
  max_span: null,
  max_look_back: null,
  max_look_forward: null,
};
const SPAN_90_DAYS = {
  ...NO_RULES,
  max_span: { quantity: 90, time_grain: 'P1D' },
};
const NO_LIMIT_FILTER = unboundedFailure(
  'Choose a start and an end date. Time range limits are on.',
);
const SPAN_90 = checkLimit('dashboard', 90, 'P1D', '90 days');
const LOOK_BACK_30 = checkLimit('dashboard', 30, 'P1D', '30 days');
const EARLIEST_30_DAYS = checkBound(
  '2026-09-30',
  'Sep 30, 2026 (30 days ago)',
  'Before the earliest start allowed (Sep 30, 2026)',
);
const LAST_90_DAYS = 'DATEADD(DATETIME("today"), -90, day) : today';
const LAST_400_DAYS = 'DATEADD(DATETIME("today"), -400, day) : today';
// The server's answer per dashboard policy, at 2026-10-30T12:00:00 UTC.
const ALERT_ANSWERS: [Record<string, unknown>, CheckAnswer][] = [
  [
    SPAN_90_DAYS,
    {
      limits: {
        ...spanLimits(SPAN_90),
        ...limitText('Limit on this dashboard', 'up to 90 days'),
      },
      ranges: {
        'Last week': checkedRange('2026-10-23', '2026-10-30'),
        'Last year': checkedRange('2025-10-30', '2026-10-30', [
          spanFailure(SPAN_90, '365 days', '2026-08-01'),
        ]),
        'No filter': checkedRange(null, null, [NO_LIMIT_FILTER]),
        [LAST_90_DAYS]: checkedRange('2026-08-01', '2026-10-30'),
      },
    },
  ],
  [
    { ...SPAN_90_DAYS, max_look_back: { quantity: 30, time_grain: 'P1D' } },
    {
      limits: {
        earliest_start: EARLIEST_30_DAYS,
        ...spanLimits(SPAN_90),
        ...limitText(
          'Limit on this dashboard',
          'up to 90 days, within the last 30 days',
        ),
      },
      ranges: {
        'Last year': checkedRange('2025-10-30', '2026-10-30', [
          spanFailure(SPAN_90, '365 days', '2026-08-01'),
          lookBackFailure(
            LOOK_BACK_30,
            'Sep 30, 2026 (30 days ago)',
            '2026-09-30',
          ),
        ]),
        [LAST_90_DAYS]: checkedRange('2026-08-01', '2026-10-30', [
          lookBackFailure(
            LOOK_BACK_30,
            'Sep 30, 2026 (30 days ago)',
            '2026-09-30',
          ),
        ]),
      },
    },
  ],
  [
    { ...NO_RULES, max_look_forward: { quantity: 0, time_grain: 'P1D' } },
    {
      limits: {
        latest_end: checkBound('2026-10-31', 'today', 'After today', {
          zero: true,
        }),
        ...limitText('Limit on this dashboard', 'no future dates'),
      },
      ranges: {
        'Next week': checkedRange('2026-10-30', '2026-11-06', [
          lookForwardFailure(
            checkLimit('dashboard', 0, 'P1D', '0 days'),
            'today',
            '2026-10-31',
          ),
        ]),
      },
    },
  ],
  [
    { ...NO_RULES, max_look_back: { quantity: 0, time_grain: 'P1D' } },
    {
      limits: {
        earliest_start: checkBound(
          '2026-10-30',
          'today',
          'Before the earliest start allowed (Oct 30, 2026)',
          { zero: true },
        ),
        ...limitText('Limit on this dashboard', 'from today'),
      },
      ranges: {
        'Last year': checkedRange('2025-10-30', '2026-10-30', [
          lookBackFailure(
            checkLimit('dashboard', 0, 'P1D', '0 days'),
            'today',
            '2026-10-30',
          ),
        ]),
      },
    },
  ],
  [
    { ...NO_RULES, max_look_back: { quantity: 0, time_grain: 'PT1H' } },
    {
      limits: {
        earliest_start: checkBound(
          '2026-10-30T12:00:00',
          'now',
          'Before the earliest start allowed (Oct 30, 2026 12:00)',
          { subDay: true, zero: true },
        ),
        ...limitText('Limit on this dashboard', 'from now'),
      },
      ranges: {
        'Last year': checkedRange('2025-10-30', '2026-10-30', [
          lookBackFailure(
            checkLimit('dashboard', 0, 'PT1H', '0 hours', true),
            'now',
            '2026-10-30T12:00:00',
          ),
        ]),
      },
    },
  ],
  [
    { ...NO_RULES, max_look_back: { quantity: 30, time_grain: 'P1D' } },
    {
      limits: {
        earliest_start: EARLIEST_30_DAYS,
        ...limitText('Limit on this dashboard', 'within the last 30 days'),
      },
      ranges: {
        'Last year': checkedRange('2025-10-30', '2026-10-30', [
          lookBackFailure(
            LOOK_BACK_30,
            'Sep 30, 2026 (30 days ago)',
            '2026-09-30',
          ),
        ]),
        'No filter': checkedRange(null, null, [NO_LIMIT_FILTER]),
      },
    },
  ],
  [
    { ...NO_RULES, max_span: { quantity: 400, time_grain: 'P1D' } },
    {
      limits: {
        today_span: checkLimit('dashboard', 400, 'P1D', '400 days'),
        use_last: { value: LAST_400_DAYS, label: '400 days' },
        ...limitText('Limit on this dashboard', 'up to 400 days'),
      },
      ranges: {
        'Last week': checkedRange('2026-10-23', '2026-10-30'),
        'Last year': checkedRange('2025-10-30', '2026-10-30'),
        [LAST_400_DAYS]: checkedRange('2025-09-25', '2026-10-30'),
      },
    },
  ],
];
const alertAnswer = (request: CheckRequest): CheckAnswer => {
  const policy = request.levels.find(
    level => level.source === 'dashboard',
  )?.policy;
  return (
    ALERT_ANSWERS.find(([known]) => isEqual(known, policy))?.[1] ?? {
      ranges: {},
    }
  );
};
const SPAN_FAILURE = {
  reason: 'MAX_SPAN_EXCEEDED',
  rule: 'max_span',
  field: 'range',
  limit: {
    source: 'dashboard',
    quantity: 90,
    time_grain: 'P1D',
    sub_day: false,
    text: '90 days',
  },
  message: "Range can't be longer than 90 days. This one is 365 days.",
  range: {
    since: '2025-10-30T00:00:00',
    until: '2026-10-30T00:00:00',
    time_offset: null,
    source: [{ kind: 'time_shift', query_index: 0, index: 0 }],
  },
};
const ALERT_TEXT =
  'The time range is longer than this dashboard allows (90 days).';
const LINK_ALERT_TEXT =
  'This link opened a time range longer than this dashboard allows (90 days).';
const CHART_ALERT_TEXT =
  'A chart on this dashboard uses a time range longer than this dashboard allows (90 days).';
const LIMITS_FAILED_TEXT =
  'Time range limits could not be loaded. Queries are paused to protect the database.';
const CHARTS_UNCHECKED_TEXT =
  'Time range limits could not be checked for some charts. Only those charts are paused.';

const limitSpies: jest.SpyInstance[] = [];

function limitsDashboardState({
  value = 'Last year',
  status = 'loaded',
  dashboard = SPAN_90_DAYS,
  holds = {},
  global = NO_RULES,
  datasets = [],
  fromLink = false,
  linkTimeFilters = fromLink ? { [TIME_FILTER]: value || 'No filter' } : {},
  editorNotice = undefined,
  emptyGrid = false,
}: {
  value?: string;
  status?: string;
  dashboard?: Record<string, unknown>;
  holds?: Record<string, unknown>;
  global?: Record<string, unknown>;
  datasets?: Record<string, unknown>[];
  fromLink?: boolean;
  linkTimeFilters?: Record<string, string> | null;
  editorNotice?: { kind: string; limits_text?: string } | null;
  emptyGrid?: boolean;
} = {}) {
  return {
    ...mockState,
    dashboardLayout: emptyGrid
      ? {
          ...undoableDashboardLayout,
          present: {
            ...undoableDashboardLayout.present,
            [DASHBOARD_GRID_ID]: {
              ...undoableDashboardLayout.present[DASHBOARD_GRID_ID],
              children: [],
            },
          },
        }
      : undoableDashboardLayout,
    dataMask: {
      [TIME_FILTER]: {
        id: TIME_FILTER,
        filterState: { value },
        extraFormData: { time_range: value },
      },
    },
    nativeFilters: {
      filters: {
        [TIME_FILTER]: {
          id: TIME_FILTER,
          name: 'Time range',
          filterType: 'filter_time',
          type: 'NATIVE_FILTER',
          chartsInScope: [],
          targets: [{}],
        },
      },
      filtersState: {},
    },
    timeRangeLimits: {
      status,
      dashboardId: LIMITS_DASHBOARD_ID,
      request: 1,
      payload:
        status === 'loaded'
          ? {
              global,
              dashboard,
              datasets,
              timezone: 'UTC',
              ...(editorNotice !== undefined && {
                editor_notice: editorNotice,
              }),
            }
          : null,
      charts: holds,
      ...(linkTimeFilters && { linkTimeFilters }),
    },
  };
}

function renderLimitsDashboard(
  state: ReturnType<typeof limitsDashboardState>,
  { filtersOpen = true } = {},
) {
  const spy = jest.spyOn(useNativeFiltersModule, 'useNativeFilters');
  limitSpies.push(spy);
  spy.mockReturnValue({
    showDashboard: true,
    missingInitialFilters: [],
    dashboardFiltersOpen: filtersOpen,
    toggleDashboardFiltersOpen: jest.fn(),
    nativeFiltersEnabled: true,
    hasFilters: true,
  });
  const store = storeWithState(state);
  render(<DashboardBuilder />, {
    useRedux: true,
    store,
    useDnd: true,
    useTheme: true,
    useRouter: true,
  });
  return store;
}

// Stands in for the mocked filter bar's title, the target of "Pick a range".
function addFilterTitle() {
  const title = document.createElement('div');
  title.id = `filter-name-${TIME_FILTER}`;
  document.body.appendChild(title);
  return title;
}

function prepareLimits(answer = alertAnswer) {
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setDirectPathToChild as jest.Mock).mockReturnValue({
    type: 'mock-direct-path',
  });
  (setDirectPathToChild as jest.Mock).mockClear();
  window.featureFlags = { TIME_RANGE_LIMITS: true };
  mockNamedTimeRangeCheck('alert-time-range', answer);
  fetchMock.clearHistory();
}

afterEach(() => {
  window.featureFlags = {};
  fetchMock.removeRoute('alert-time-range');
  fetchMock.removeRoute('alert-limits');
  limitSpies.splice(0).forEach(spy => spy.mockRestore());
});

test('limits failed: the limits-failed alert with Retry, one GET per click', async () => {
  prepareLimits();
  fetchMock.get(LIMITS_GET, 500, { name: 'alert-limits' });
  renderLimitsDashboard(limitsDashboardState({ status: 'failed' }));

  expect(
    screen.getByText(
      'Time range limits could not be loaded. Queries are paused to protect the database.',
    ),
  ).toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
  await screen.findByRole('button', { name: 'Retry' });
  expect(fetchMock.callHistory.calls('alert-limits')).toHaveLength(1);

  await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
  await screen.findByRole('button', { name: 'Retry' });
  expect(fetchMock.callHistory.calls('alert-limits')).toHaveLength(2);
});

test('chart ranges could not be checked: the alert says only those charts are paused, Retry checks them again once per click', async () => {
  prepareLimits();
  fetchMock.get(
    LIMITS_GET,
    { result: { global: NO_RULES, dashboard: SPAN_90_DAYS, datasets: [] } },
    { name: 'alert-limits' },
  );
  fetchMock.post(
    'glob:*/api/v1/time_range_limits/chart_ranges/',
    { status: 500, body: {} },
    { name: 'alert-chart-ranges' },
  );
  const state = limitsDashboardState({
    value: 'Last week',
    holds: {
      [sliceId]: {
        signature: JSON.stringify(chartQueries[sliceId].form_data),
        status: 'unavailable',
      },
    },
  });
  renderLimitsDashboard({
    ...state,
    charts: {
      ...state.charts,
      [sliceId]: { ...state.charts[sliceId], triggerQuery: true },
    },
  });

  expect(screen.getByText(CHARTS_UNCHECKED_TEXT)).toHaveAttribute(
    'id',
    LIMITS_FAILED_TEXT_ID,
  );
  expect(screen.queryByText(LIMITS_FAILED_TEXT)).not.toBeInTheDocument();

  try {
    const retry = screen.getByRole('button', { name: 'Retry' });
    await userEvent.click(retry);
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('alert-chart-ranges')).toHaveLength(1),
    );
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Retry' })).not.toHaveClass(
        'ant-btn-loading',
      ),
    );
    expect(screen.getByRole('button', { name: 'Retry' })).toBe(retry);
    expect(screen.getByText(CHARTS_UNCHECKED_TEXT)).toBeInTheDocument();

    await userEvent.click(retry);
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('alert-chart-ranges')).toHaveLength(2),
    );
    expect(fetchMock.callHistory.calls('alert-limits')).toHaveLength(2);
  } finally {
    fetchMock.removeRoute('alert-chart-ranges');
  }
});

test('a dataset level that could not be read: Retry loads the limits again, then the chart is checked and runs', async () => {
  prepareLimits();
  const datasetId = Number(
    String(chartQueries[sliceId].form_data.datasource).split('__')[0],
  );
  const dataset = { id: datasetId, name: 'birth_names', policy: NO_RULES };
  fetchMock.get(
    LIMITS_GET,
    {
      result: {
        global: NO_RULES,
        dashboard: SPAN_90_DAYS,
        datasets: [dataset],
        timezone: 'UTC',
      },
    },
    { name: 'alert-limits' },
  );
  fetchMock.post(
    'glob:*/api/v1/time_range_limits/chart_ranges/',
    ({ options }: { options: { body?: unknown } }) => {
      const body = JSON.parse(String(options.body));
      const datasetUnread = body.levels.datasets.some(
        (level: { id: number; error?: object }) =>
          level.id === datasetId && level.error,
      );
      return {
        result: {
          now: '2026-10-30T12:00:00',
          today: '2026-10-30T00:00:00',
          timezone: 'UTC',
          charts: body.charts.map((entry: { key: string }) =>
            judged(
              {
                key: entry.key,
                status: 'ok',
                dataset_id: datasetId,
                dashboard_id: LIMITS_DASHBOARD_ID,
                ranges: [
                  {
                    since: '2026-10-23T00:00:00',
                    until: '2026-10-30T00:00:00',
                    time_offset: null,
                    source: [
                      { kind: 'granularity', query_index: 0, index: null },
                    ],
                  },
                ],
              },
              { status: datasetUnread ? 'unavailable' : 'valid' },
            ),
          ),
        },
      };
    },
    { name: 'alert-chart-ranges' },
  );
  const state = limitsDashboardState({
    value: 'Last week',
    holds: {
      [sliceId]: {
        signature: JSON.stringify(chartQueries[sliceId].form_data),
        status: 'unavailable',
      },
    },
    datasets: [
      {
        ...dataset,
        error: {
          message: 'Time range limits could not be loaded.',
          error_type: 'TIME_RANGE_LIMIT_ERROR',
        },
      },
    ],
  });
  const store = renderLimitsDashboard({
    ...state,
    charts: {
      ...state.charts,
      [sliceId]: { ...state.charts[sliceId], triggerQuery: true },
    },
  });

  expect(screen.getByText(CHARTS_UNCHECKED_TEXT)).toBeInTheDocument();
  expect(screen.queryByText(LIMITS_FAILED_TEXT)).not.toBeInTheDocument();

  try {
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() =>
      expect(store.getState().timeRangeLimits.charts[sliceId].status).toBe(
        'valid',
      ),
    );
    expect(fetchMock.callHistory.calls('alert-limits')).toHaveLength(1);
    expect(fetchMock.callHistory.calls('alert-chart-ranges')).toHaveLength(1);
    await waitFor(() =>
      expect(screen.queryByText(CHARTS_UNCHECKED_TEXT)).not.toBeInTheDocument(),
    );
    expect(screen.queryByText(LIMITS_FAILED_TEXT)).not.toBeInTheDocument();
  } finally {
    fetchMock.removeRoute('alert-chart-ranges');
  }
});

test('Retry from a held chart: the limits-failed text while the limits reload, only those charts are paused while the chart is checked again', async () => {
  prepareLimits();
  let releaseLimits: () => void = () => {};
  let releaseChartRanges: () => void = () => {};
  fetchMock.get(
    LIMITS_GET,
    () =>
      new Promise(resolve => {
        releaseLimits = () =>
          resolve({
            result: { global: NO_RULES, dashboard: SPAN_90_DAYS, datasets: [] },
          });
      }),
    { name: 'alert-limits' },
  );
  fetchMock.post(
    'glob:*/api/v1/time_range_limits/chart_ranges/',
    () =>
      new Promise(resolve => {
        releaseChartRanges = () => resolve({ status: 500, body: {} });
      }),
    { name: 'alert-chart-ranges' },
  );
  const state = limitsDashboardState({
    value: 'Last week',
    holds: {
      [sliceId]: {
        signature: JSON.stringify(chartQueries[sliceId].form_data),
        status: 'unavailable',
      },
    },
  });
  const store = renderLimitsDashboard({
    ...state,
    charts: {
      ...state.charts,
      [sliceId]: { ...state.charts[sliceId], triggerQuery: true },
    },
  });
  const retry = screen.getByRole('button', { name: 'Retry' });

  try {
    await userEvent.click(retry);

    await waitFor(() => expect(retry).toHaveClass('ant-btn-loading'));
    expect(store.getState().timeRangeLimits.status).toBe('loading');
    expect(screen.getByText(LIMITS_FAILED_TEXT)).toHaveAttribute(
      'id',
      LIMITS_FAILED_TEXT_ID,
    );
    expect(screen.queryByText(CHARTS_UNCHECKED_TEXT)).not.toBeInTheDocument();
    expect(fetchMock.callHistory.calls('alert-chart-ranges')).toHaveLength(0);

    releaseLimits();
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('alert-chart-ranges')).toHaveLength(1),
    );
    expect(store.getState().timeRangeLimits.status).toBe('loaded');
    expect(retry).toHaveClass('ant-btn-loading');
    expect(screen.getByText(CHARTS_UNCHECKED_TEXT)).toHaveAttribute(
      'id',
      LIMITS_FAILED_TEXT_ID,
    );
    expect(screen.queryByText(LIMITS_FAILED_TEXT)).not.toBeInTheDocument();

    releaseChartRanges();
    await waitFor(() => expect(retry).not.toHaveClass('ant-btn-loading'));
    expect(store.getState().timeRangeLimits.charts[sliceId].status).toBe(
      'unavailable',
    );
    expect(screen.getByText(CHARTS_UNCHECKED_TEXT)).toBeInTheDocument();
    expect(screen.queryByText(LIMITS_FAILED_TEXT)).not.toBeInTheDocument();
  } finally {
    fetchMock.removeRoute('alert-chart-ranges');
  }
});

test('a held chart whose Retry finds the limits failing: the limits-failed text while they reload and after', async () => {
  prepareLimits();
  fetchMock.get(
    LIMITS_GET,
    () => new Promise(resolve => setTimeout(() => resolve(500), 200)),
    { name: 'alert-limits' },
  );
  const state = limitsDashboardState({
    value: 'Last week',
    holds: {
      [sliceId]: {
        signature: JSON.stringify(chartQueries[sliceId].form_data),
        status: 'unavailable',
      },
    },
  });
  const store = renderLimitsDashboard(state);
  const retry = screen.getByRole('button', { name: 'Retry' });

  await userEvent.click(retry);

  await waitFor(() => expect(retry).toHaveClass('ant-btn-loading'));
  expect(store.getState().timeRangeLimits.status).toBe('loading');
  expect(screen.getByText(LIMITS_FAILED_TEXT)).toBeInTheDocument();
  expect(screen.queryByText(CHARTS_UNCHECKED_TEXT)).not.toBeInTheDocument();

  await waitFor(() => expect(retry).not.toHaveClass('ant-btn-loading'));
  expect(screen.getByText(LIMITS_FAILED_TEXT)).toHaveAttribute(
    'id',
    LIMITS_FAILED_TEXT_ID,
  );
  expect(store.getState().timeRangeLimits.status).toBe('failed');
  expect(screen.queryByText(CHARTS_UNCHECKED_TEXT)).not.toBeInTheDocument();
  expect(fetchMock.callHistory.calls('alert-limits')).toHaveLength(1);
});

test('limits loading: the dashboard content is busy and has no alert', async () => {
  prepareLimits();
  renderLimitsDashboard(limitsDashboardState({ status: 'loading' }));

  expect(screen.getByTestId('dashboard-content-wrapper')).toHaveAttribute(
    'aria-busy',
    'true',
  );
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

test('a Time Range value over the span: limits-failed alert with both buttons, focus goes to the filter', async () => {
  prepareLimits();
  const title = addFilterTitle();
  try {
    renderLimitsDashboard(limitsDashboardState());

    expect(await screen.findByText(ALERT_TEXT)).toBeInTheDocument();
    expect(
      await screen.findByRole('button', { name: 'Use last 90 days' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Pick a range' }),
    ).toBeInTheDocument();
    expect(
      screen.getByTestId('dashboard-content-wrapper').firstElementChild,
    ).toBe(screen.getByTestId('time-range-limits-alert'));
    await waitFor(() =>
      expect(setDirectPathToChild).toHaveBeenCalledWith([TIME_FILTER]),
    );
    expect(setDirectPathToChild).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole('button', { name: 'Pick a range' }));
    expect(setDirectPathToChild).toHaveBeenCalledTimes(2);
    expect(setDirectPathToChild).toHaveBeenLastCalledWith([TIME_FILTER]);
  } finally {
    title.remove();
  }
});

test('"Use last 90 days" sets the value on the filter and applies it, without error keys', async () => {
  prepareLimits();
  const updateDataMaskSpy = jest.spyOn(dataMaskActions, 'updateDataMask');
  limitSpies.push(updateDataMaskSpy);
  const store = renderLimitsDashboard(limitsDashboardState());

  await userEvent.click(
    await screen.findByRole('button', { name: 'Use last 90 days' }),
  );

  const value = 'DATEADD(DATETIME("today"), -90, day) : today';
  expect(updateDataMaskSpy).toHaveBeenCalledWith(TIME_FILTER, {
    extraFormData: { time_range: value },
    filterState: { value },
  });
  expect(store.getState().dataMask[TIME_FILTER]).toEqual({
    id: TIME_FILTER,
    extraFormData: { time_range: value },
    filterState: { value },
    ownState: {},
  });
  await waitFor(() =>
    expect(screen.queryByText(ALERT_TEXT)).not.toBeInTheDocument(),
  );
});

test('"Use last 90 days" is hidden when that value breaks another rule', async () => {
  prepareLimits();
  renderLimitsDashboard(
    limitsDashboardState({
      dashboard: {
        ...SPAN_90_DAYS,
        max_look_back: { quantity: 30, time_grain: 'P1D' },
      },
    }),
  );

  expect(await screen.findByText(ALERT_TEXT)).toBeInTheDocument();
  await waitFor(() => expect(screen.getAllByRole('button')).toBeTruthy());
  expect(
    screen.queryByRole('button', { name: 'Use last 90 days' }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Pick a range' })).toBeVisible();
});

[
  {
    value: 'Next week',
    rules: { max_look_forward: { quantity: 0, time_grain: 'P1D' } },
    fromLink: false,
    text: 'The time range ends later than this dashboard allows (today).',
  },
  {
    value: 'Next week',
    rules: { max_look_forward: { quantity: 0, time_grain: 'P1D' } },
    fromLink: true,
    text: 'This link opened a time range that ends later than this dashboard allows (today).',
  },
  {
    value: 'Last year',
    rules: { max_look_back: { quantity: 0, time_grain: 'P1D' } },
    fromLink: false,
    text: 'The time range starts earlier than this dashboard allows (today).',
  },
  {
    value: 'Last year',
    rules: { max_look_back: { quantity: 0, time_grain: 'P1D' } },
    fromLink: true,
    text: 'This link opened a time range that starts earlier than this dashboard allows (today).',
  },
  {
    value: 'Last year',
    rules: { max_look_back: { quantity: 0, time_grain: 'PT1H' } },
    fromLink: false,
    text: 'The time range starts earlier than this dashboard allows (now).',
  },
  {
    value: 'Last year',
    rules: { max_look_back: { quantity: 30, time_grain: 'P1D' } },
    fromLink: true,
    text: 'This link opened a time range that starts earlier than this dashboard allows (30 days).',
  },
  {
    value: '',
    rules: { max_look_back: { quantity: 30, time_grain: 'P1D' } },
    fromLink: false,
    text: 'The time range has no start or end date.',
  },
  {
    value: '',
    rules: { max_look_back: { quantity: 30, time_grain: 'P1D' } },
    fromLink: true,
    text: 'This link opened a time range with no start or end date.',
  },
].forEach(({ value, rules, fromLink, text }) =>
  test(`each reason has its own sentence, ${fromLink ? 'from a link' : 'from a saved default'}: ${text}`, async () => {
    prepareLimits();
    renderLimitsDashboard(
      limitsDashboardState({
        value,
        dashboard: { ...NO_RULES, ...rules },
        fromLink,
      }),
    );

    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Pick a range' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /^Use last/ }),
    ).not.toBeInTheDocument();
  }),
);

test('a range from the chart itself: the same alert without buttons, focus stays where it was', async () => {
  prepareLimits();
  renderLimitsDashboard(
    limitsDashboardState({
      value: 'Last week',
      holds: {
        5: {
          signature: '{}',
          status: 'invalid',
          failures: [SPAN_FAILURE],
          attribution: { filterId: null, filterValue: null, chart: true },
        },
      },
    }),
  );

  expect(await screen.findByText(CHART_ALERT_TEXT)).toBeInTheDocument();
  expect(screen.queryByRole('button')).toBeNull();
  const wrapper = screen.getByTestId('time-range-limits-alert');
  const alert = within(wrapper).getByRole('alert');
  await act(() => new Promise(resolve => setTimeout(resolve, 300)));
  expect(alert).not.toHaveFocus();
  expect(wrapper.contains(document.activeElement)).toBe(false);
  expect(alert).not.toHaveAttribute('tabindex');
  expect(setDirectPathToChild).not.toHaveBeenCalled();
});

test('a chart with no start or end date of its own: the bounded range sentence, not the link one', async () => {
  prepareLimits();
  renderLimitsDashboard(
    limitsDashboardState({
      value: 'Last week',
      holds: {
        5: {
          signature: '{}',
          status: 'unbounded',
          failures: [
            {
              ...SPAN_FAILURE,
              reason: 'UNBOUNDED_RANGE',
              rule: null,
              limit: null,
              range: { ...SPAN_FAILURE.range, since: null, until: null },
            },
          ],
          attribution: { filterId: null, filterValue: null, chart: true },
        },
      },
    }),
  );

  expect(
    await screen.findByText(
      'This chart requires a bounded time range. Ask a dashboard editor to add or scope a time range filter.',
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText(/This link opened/)).not.toBeInTheDocument();
});

test('bar open: focus waits until the bar lists the invalid filter', async () => {
  prepareLimits();
  renderLimitsDashboard(limitsDashboardState());
  await screen.findByRole('button', { name: 'Use last 90 days' });
  expect(setDirectPathToChild).not.toHaveBeenCalled();

  const title = addFilterTitle();
  try {
    await waitFor(() =>
      expect(setDirectPathToChild).toHaveBeenCalledWith([TIME_FILTER]),
    );
  } finally {
    title.remove();
  }
});

test('a chart held before the filter check answers: the filter case wins and focus goes to the filter once', async () => {
  prepareLimits();
  fetchMock.removeRoute('alert-time-range');
  mockNamedTimeRangeCheck(
    'alert-time-range',
    request =>
      new Promise(resolve =>
        setTimeout(() => resolve(alertAnswer(request)), 300),
      ),
  );
  const title = addFilterTitle();
  try {
    renderLimitsDashboard(
      limitsDashboardState({
        holds: {
          5: {
            signature: '{}',
            status: 'invalid',
            failures: [
              {
                ...SPAN_FAILURE,
                range: {
                  ...SPAN_FAILURE.range,
                  source: [{ kind: 'time_range', query_index: 0, index: null }],
                },
              },
            ],
            attribution: {
              filterId: TIME_FILTER,
              filterValue: 'Last year',
              chart: false,
            },
          },
        },
      }),
    );
    expect(
      screen.queryByTestId('time-range-limits-alert'),
    ).not.toBeInTheDocument();

    expect(
      await screen.findByRole(
        'button',
        { name: 'Use last 90 days' },
        { timeout: 2000 },
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Pick a range' }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(setDirectPathToChild).toHaveBeenCalledWith([TIME_FILTER]),
    );
    expect(setDirectPathToChild).toHaveBeenCalledTimes(1);
  } finally {
    title.remove();
  }
});

test('a chart judged after load shows the alert without moving focus', async () => {
  prepareLimits();
  const store = renderLimitsDashboard(
    limitsDashboardState({ value: 'Last week' }),
  );
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('alert-time-range')).toHaveLength(1),
  );
  await new Promise(resolve => setTimeout(resolve, 100));
  const input = document.createElement('input');
  document.body.appendChild(input);
  try {
    input.focus();
    store.dispatch({
      type: 'CHART_RANGES_HOLD',
      dashboardId: LIMITS_DASHBOARD_ID,
      chartId: 7,
      hold: {
        signature: '{}',
        status: 'invalid',
        failures: [SPAN_FAILURE],
        attribution: { filterId: null, filterValue: null, chart: true },
      },
    });

    expect(await screen.findByText(CHART_ALERT_TEXT)).toBeInTheDocument();
    await new Promise(resolve => setTimeout(resolve, 100));
    expect(input).toHaveFocus();
    expect(setDirectPathToChild).not.toHaveBeenCalled();
  } finally {
    input.remove();
  }
});

test('focus moves only once: a later render of the alert leaves it alone', async () => {
  prepareLimits();
  const title = addFilterTitle();
  try {
    const store = renderLimitsDashboard(limitsDashboardState());
    await waitFor(() =>
      expect(setDirectPathToChild).toHaveBeenCalledWith([TIME_FILTER]),
    );

    store.dispatch({
      type: 'CHART_RANGES_HOLD',
      dashboardId: LIMITS_DASHBOARD_ID,
      chartId: 9,
      hold: { signature: '{}', status: 'checking' },
    });
    await new Promise(resolve => setTimeout(resolve, 300));

    expect(setDirectPathToChild).toHaveBeenCalledTimes(1);
  } finally {
    title.remove();
  }
});

test('bar open, the filter not in the page (horizontal overflow): "Pick a range" asks the bar to show the filter', async () => {
  prepareLimits();
  renderLimitsDashboard(limitsDashboardState());
  await screen.findByRole('button', { name: 'Use last 90 days' });
  expect(setDirectPathToChild).not.toHaveBeenCalled();

  await userEvent.click(screen.getByRole('button', { name: 'Pick a range' }));

  expect(setDirectPathToChild).toHaveBeenCalledTimes(1);
  expect(setDirectPathToChild).toHaveBeenCalledWith([TIME_FILTER]);
});

test('with the filter bar collapsed, focus goes to the first button of the alert', async () => {
  prepareLimits();
  const title = addFilterTitle();
  try {
    renderLimitsDashboard(limitsDashboardState(), {
      filtersOpen: false,
    });

    const useLast = await screen.findByRole('button', {
      name: 'Use last 90 days',
    });
    await waitFor(() => expect(useLast).toHaveFocus());
    expect(setDirectPathToChild).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole('button', { name: 'Pick a range' }));
    expect(useLast).toHaveFocus();
    expect(setDirectPathToChild).not.toHaveBeenCalled();
  } finally {
    title.remove();
  }
});

test('the alert goes once nothing is invalid', async () => {
  prepareLimits();
  const store = renderLimitsDashboard(limitsDashboardState());
  expect(await screen.findByText(ALERT_TEXT)).toBeInTheDocument();

  store.dispatch(
    dataMaskActions.updateDataMask(TIME_FILTER, {
      extraFormData: { time_range: 'Last week' },
      filterState: { value: 'Last week' },
    }),
  );

  await waitFor(() =>
    expect(screen.queryByText(ALERT_TEXT)).not.toBeInTheDocument(),
  );
});

test('flag off: no alert, no busy state, no time range check', async () => {
  prepareLimits();
  window.featureFlags = {};
  renderLimitsDashboard(limitsDashboardState({ status: 'failed' }));

  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(screen.getByTestId('dashboard-content-wrapper')).not.toHaveAttribute(
    'aria-busy',
  );
  expect(fetchMock.callHistory.calls('alert-time-range')).toHaveLength(0);
});

const USE_LAST_VALUE = 'DATEADD(DATETIME("today"), -90, day) : today';

// A chart the server rejected for the Time Range filter's applied value.
const markedHold = (filterValue: string) => ({
  signature: '{}',
  status: 'rejected',
  failures: [
    {
      ...SPAN_FAILURE,
      range: {
        ...SPAN_FAILURE.range,
        source: [{ kind: 'time_range', query_index: 0, index: null }],
      },
    },
  ],
  attribution: { filterId: TIME_FILTER, filterValue, chart: false },
});

const holdChart = (hold: object, chartId = 5) => ({
  type: 'CHART_RANGES_HOLD',
  dashboardId: LIMITS_DASHBOARD_ID,
  chartId,
  hold,
});

const pause = (ms = 200) =>
  act(() => new Promise(resolve => setTimeout(resolve, ms)));

// The load's first judgement (no problem) has settled.
async function loadSettled() {
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('alert-time-range').length,
    ).toBeGreaterThan(0),
  );
  await pause();
}

// What a 400 for the applied value does: the chart is checked and sent, the
// server rejects it, the limits load again and the re-check marks the filter.
function rejectAfterApply(
  store: ReturnType<typeof renderLimitsDashboard>,
  value: string,
) {
  act(() => {
    store.dispatch(holdChart({ signature: '{}', status: 'checking' }));
    store.dispatch(holdChart({ signature: '{}', status: 'queried' }));
    store.dispatch(holdChart({ signature: '{}', status: 'rejected' }));
    store.dispatch({
      type: 'TIME_RANGE_LIMITS_LOADING',
      dashboardId: LIMITS_DASHBOARD_ID,
      request: 2,
    });
    store.dispatch({
      type: 'TIME_RANGE_LIMITS_LOADED',
      request: 2,
      payload: {
        global: NO_RULES,
        dashboard: SPAN_90_DAYS,
        datasets: [],
        timezone: 'UTC',
      },
    });
    store.dispatch(holdChart(markedHold(value)));
  });
}

test('a page opened from a link names the link; once the viewer changes the value and the server rejects it, the sentence is neutral', async () => {
  prepareLimits();
  const store = renderLimitsDashboard(limitsDashboardState({ fromLink: true }));

  expect(await screen.findByText(LINK_ALERT_TEXT)).toBeInTheDocument();
  expect(screen.queryByText(ALERT_TEXT)).not.toBeInTheDocument();

  act(() => {
    store.dispatch(
      dataMaskActions.updateDataMask(TIME_FILTER, {
        extraFormData: { time_range: 'Last week' },
        filterState: { value: 'Last week' },
      }),
    );
  });
  await waitFor(() =>
    expect(screen.queryByText(LINK_ALERT_TEXT)).not.toBeInTheDocument(),
  );
  rejectAfterApply(store, 'Last week');

  expect(await screen.findByText(ALERT_TEXT)).toBeInTheDocument();
  expect(screen.queryByText(/This link opened/)).not.toBeInTheDocument();
});

test.each([
  ['a link that set only another filter', { 'NATIVE_FILTER-country': 'US' }],
  [
    'a link that set the filter to another value',
    { [TIME_FILTER]: 'Last week' },
  ],
])(
  'a saved default after %s gets the neutral sentence',
  async (_, linkTimeFilters) => {
    prepareLimits();
    renderLimitsDashboard(limitsDashboardState({ linkTimeFilters }));

    expect(await screen.findByText(ALERT_TEXT)).toBeInTheDocument();
    expect(screen.queryByText(/This link opened/)).not.toBeInTheDocument();
  },
);

test("a server rejection after the user's Apply filters moves focus once to the filter", async () => {
  prepareLimits();
  const title = addFilterTitle();
  try {
    const store = renderLimitsDashboard(
      limitsDashboardState({ value: 'Last week' }),
    );
    await loadSettled();
    expect(setDirectPathToChild).not.toHaveBeenCalled();

    act(() => {
      store.dispatch(setTimeRangeUserApply({ [TIME_FILTER]: 'Last week' }));
    });
    rejectAfterApply(store, 'Last week');

    await waitFor(() =>
      expect(setDirectPathToChild).toHaveBeenCalledWith([TIME_FILTER]),
    );
    expect(store.getState().timeRangeLimits.userApply).toBeUndefined();
    act(() => {
      store.dispatch(holdChart({ signature: '{}', status: 'checking' }, 9));
    });
    await pause();
    expect(setDirectPathToChild).toHaveBeenCalledTimes(1);
  } finally {
    title.remove();
  }
});

test('a server rejection under tightened limits moves focus to the filter before any chart check marks it', async () => {
  prepareLimits();
  const title = addFilterTitle();
  try {
    const store = renderLimitsDashboard(
      limitsDashboardState({
        value: 'Last week',
        dashboard: {
          ...NO_RULES,
          max_span: { quantity: 400, time_grain: 'P1D' },
        },
      }),
    );
    await loadSettled();
    expect(setDirectPathToChild).not.toHaveBeenCalled();

    act(() => {
      store.dispatch(setTimeRangeUserApply({ [TIME_FILTER]: 'Last year' }));
      store.dispatch(
        dataMaskActions.updateDataMask(TIME_FILTER, {
          extraFormData: { time_range: 'Last year' },
          filterState: { value: 'Last year' },
        }),
      );
      store.dispatch(holdChart({ signature: '{}', status: 'checking' }));
      store.dispatch(holdChart({ signature: '{}', status: 'queried' }));
    });
    act(() => {
      store.dispatch(holdChart({ signature: '{}', status: 'rejected' }));
      store.dispatch({
        type: 'TIME_RANGE_LIMITS_LOADING',
        dashboardId: LIMITS_DASHBOARD_ID,
        request: 2,
      });
    });
    act(() => {
      store.dispatch({
        type: 'TIME_RANGE_LIMITS_LOADED',
        request: 2,
        payload: {
          global: NO_RULES,
          dashboard: SPAN_90_DAYS,
          datasets: [],
          timezone: 'UTC',
        },
      });
    });

    await waitFor(() =>
      expect(setDirectPathToChild).toHaveBeenCalledWith([TIME_FILTER]),
    );
    expect(store.getState().timeRangeLimits.userApply).toBeUndefined();
    await pause();
    expect(setDirectPathToChild).toHaveBeenCalledTimes(1);
  } finally {
    title.remove();
  }
});

test('a rejection whose reloaded limits are checked after the charts settle moves focus once that check answers', async () => {
  prepareLimits();
  let release!: () => void;
  const held = new Promise<void>(done => {
    release = done;
  });
  fetchMock.removeRoute('alert-time-range');
  mockNamedTimeRangeCheck('alert-time-range', async request => {
    const policy = request.levels.find(
      level => level.source === 'dashboard',
    )?.policy;
    if (
      isEqual(policy, SPAN_90_DAYS) &&
      request.ranges.some(range => range.time_range === 'Last year')
    ) {
      await held;
    }
    return alertAnswer(request);
  });
  const title = addFilterTitle();
  try {
    const store = renderLimitsDashboard(
      limitsDashboardState({
        value: 'Last week',
        dashboard: {
          ...NO_RULES,
          max_span: { quantity: 400, time_grain: 'P1D' },
        },
      }),
    );
    await loadSettled();

    act(() => {
      store.dispatch(setTimeRangeUserApply({ [TIME_FILTER]: 'Last year' }));
      store.dispatch(
        dataMaskActions.updateDataMask(TIME_FILTER, {
          extraFormData: { time_range: 'Last year' },
          filterState: { value: 'Last year' },
        }),
      );
      store.dispatch(
        holdChart({ signature: '{}', status: 'checking' }, sliceId),
      );
      store.dispatch(
        holdChart({ signature: '{}', status: 'queried' }, sliceId),
      );
      store.dispatch(chartUpdateStarted(new AbortController(), {}, sliceId));
    });
    await pause();
    expect(store.getState().timeRangeLimits.userApply).toBeDefined();

    act(() => {
      store.dispatch(
        chartUpdateFailed(
          [{ errors: [{ error_type: ErrorTypeEnum.TIME_RANGE_LIMIT_ERROR }] }],
          sliceId,
        ),
      );
      store.dispatch(
        holdChart({ signature: '{}', status: 'rejected' }, sliceId),
      );
      store.dispatch({
        type: 'TIME_RANGE_LIMITS_LOADING',
        dashboardId: LIMITS_DASHBOARD_ID,
        request: 2,
      });
    });
    act(() => {
      store.dispatch({
        type: 'TIME_RANGE_LIMITS_LOADED',
        request: 2,
        payload: {
          global: NO_RULES,
          dashboard: SPAN_90_DAYS,
          datasets: [],
          timezone: 'UTC',
        },
      });
    });
    await pause();

    expect(setDirectPathToChild).not.toHaveBeenCalled();
    expect(store.getState().timeRangeLimits.userApply).toBeDefined();

    await act(async () => {
      release();
    });

    await waitFor(() =>
      expect(setDirectPathToChild).toHaveBeenCalledWith([TIME_FILTER]),
    );
    expect(store.getState().timeRangeLimits.userApply).toBeUndefined();
    await pause();
    expect(setDirectPathToChild).toHaveBeenCalledTimes(1);
  } finally {
    title.remove();
  }
});

test('limits tightened after an Apply without a server rejection do not move focus', async () => {
  prepareLimits();
  const title = addFilterTitle();
  try {
    const store = renderLimitsDashboard(
      limitsDashboardState({
        value: 'Last week',
        dashboard: {
          ...NO_RULES,
          max_span: { quantity: 400, time_grain: 'P1D' },
        },
      }),
    );
    await loadSettled();

    act(() => {
      store.dispatch(setTimeRangeUserApply({ [TIME_FILTER]: 'Last year' }));
      store.dispatch(
        dataMaskActions.updateDataMask(TIME_FILTER, {
          extraFormData: { time_range: 'Last year' },
          filterState: { value: 'Last year' },
        }),
      );
      store.dispatch(holdChart({ signature: '{}', status: 'checking' }));
      store.dispatch({
        type: 'TIME_RANGE_LIMITS_LOADING',
        dashboardId: LIMITS_DASHBOARD_ID,
        request: 2,
      });
    });
    act(() => {
      store.dispatch({
        type: 'TIME_RANGE_LIMITS_LOADED',
        request: 2,
        payload: {
          global: NO_RULES,
          dashboard: SPAN_90_DAYS,
          datasets: [],
          timezone: 'UTC',
        },
      });
    });
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls('alert-time-range').length,
      ).toBeGreaterThan(1),
    );
    await pause();

    expect(setDirectPathToChild).not.toHaveBeenCalled();
  } finally {
    title.remove();
  }
});

test('a server rejection after "Use last 90 days" moves focus to the filter again', async () => {
  prepareLimits();
  const title = addFilterTitle();
  try {
    const store = renderLimitsDashboard(limitsDashboardState());
    await waitFor(() => expect(setDirectPathToChild).toHaveBeenCalledTimes(1));

    await userEvent.click(
      screen.getByRole('button', { name: 'Use last 90 days' }),
    );
    expect(store.getState().timeRangeLimits.userApply?.filters).toEqual({
      [TIME_FILTER]: USE_LAST_VALUE,
    });
    await waitFor(() =>
      expect(screen.queryByText(ALERT_TEXT)).not.toBeInTheDocument(),
    );
    rejectAfterApply(store, USE_LAST_VALUE);

    await waitFor(() => expect(setDirectPathToChild).toHaveBeenCalledTimes(2));
    expect(setDirectPathToChild).toHaveBeenLastCalledWith([TIME_FILTER]);
  } finally {
    title.remove();
  }
});

test.each(['ON_REFRESH', 'SET_ACTIVE_TAB', 'SET_ACTIVE_TABS'])(
  'after %s (Refresh dashboard, auto-refresh, a tab), a server rejection does not move focus',
  async type => {
    prepareLimits();
    const title = addFilterTitle();
    try {
      const store = renderLimitsDashboard(
        limitsDashboardState({ value: 'Last week' }),
      );
      await loadSettled();

      act(() => {
        store.dispatch(setTimeRangeUserApply({ [TIME_FILTER]: 'Last week' }));
        store.dispatch({ type });
      });
      rejectAfterApply(store, 'Last week');

      expect(await screen.findByText(ALERT_TEXT)).toBeInTheDocument();
      await pause();
      expect(setDirectPathToChild).not.toHaveBeenCalled();
    } finally {
      title.remove();
    }
  },
);

test("once the Apply's charts settle with no problem, a later rejection does not move focus", async () => {
  prepareLimits();
  const title = addFilterTitle();
  try {
    const store = renderLimitsDashboard(
      limitsDashboardState({ value: 'Last week' }),
    );
    await loadSettled();

    act(() => {
      store.dispatch(setTimeRangeUserApply({ [TIME_FILTER]: 'Last week' }));
      store.dispatch(holdChart({ signature: '{}', status: 'checking' }));
      store.dispatch(holdChart({ signature: '{}', status: 'queried' }));
    });
    await waitFor(() =>
      expect(store.getState().timeRangeLimits.userApply).toBeUndefined(),
    );
    act(() => {
      store.dispatch(holdChart(markedHold('Last week')));
    });

    expect(await screen.findByText(ALERT_TEXT)).toBeInTheDocument();
    await pause();
    expect(setDirectPathToChild).not.toHaveBeenCalled();
  } finally {
    title.remove();
  }
});

test("a rejection while the filter's check is pending moves focus only once the check answers", async () => {
  prepareLimits();
  let release!: () => void;
  const held = new Promise<void>(done => {
    release = done;
  });
  fetchMock.removeRoute('alert-time-range');
  mockNamedTimeRangeCheck('alert-time-range', async request => {
    if (request.ranges.some(range => range.time_range === 'Last year')) {
      await held;
    }
    return alertAnswer(request);
  });
  const title = addFilterTitle();
  try {
    const store = renderLimitsDashboard(
      limitsDashboardState({ value: 'Last week' }),
    );
    await loadSettled();

    act(() => {
      store.dispatch(setTimeRangeUserApply({ [TIME_FILTER]: 'Last year' }));
      store.dispatch(
        dataMaskActions.updateDataMask(TIME_FILTER, {
          extraFormData: { time_range: 'Last year' },
          filterState: { value: 'Last year' },
        }),
      );
    });
    rejectAfterApply(store, 'Last year');
    await pause();

    expect(setDirectPathToChild).not.toHaveBeenCalled();
    expect(store.getState().timeRangeLimits.userApply).toBeDefined();

    await act(async () => {
      release();
    });

    await waitFor(() =>
      expect(setDirectPathToChild).toHaveBeenCalledWith([TIME_FILTER]),
    );
    await pause();
    expect(setDirectPathToChild).toHaveBeenCalledTimes(1);
  } finally {
    title.remove();
  }
});

test("with the filter bar collapsed, a rejection after the user's Apply focuses the alert's first button", async () => {
  prepareLimits();
  const store = renderLimitsDashboard(
    limitsDashboardState({ value: 'Last week' }),
    { filtersOpen: false },
  );
  await loadSettled();

  act(() => {
    store.dispatch(setTimeRangeUserApply({ [TIME_FILTER]: 'Last week' }));
  });
  rejectAfterApply(store, 'Last week');

  const alert = await screen.findByTestId('time-range-limits-alert');
  await waitFor(() =>
    expect(within(alert).getAllByRole('button')[0]).toHaveFocus(),
  );
  expect(setDirectPathToChild).not.toHaveBeenCalled();
});

test('the limits-failed sentence has the id Apply filters points at', async () => {
  prepareLimits();
  renderLimitsDashboard(limitsDashboardState({ status: 'failed' }));

  expect(
    screen.getByText(
      'Time range limits could not be loaded. Queries are paused to protect the database.',
    ),
  ).toHaveAttribute('id', LIMITS_FAILED_TEXT_ID);
});

test('the limits-failed alert sentence has its id', async () => {
  prepareLimits();
  renderLimitsDashboard(limitsDashboardState());

  expect(await screen.findByText(ALERT_TEXT)).toHaveAttribute(
    'id',
    LIMITS_ALERT_TEXT_ID,
  );
});

test('Retry keeps focus: the alert stays with a loading Retry, and focus stays on Retry after another failure', async () => {
  prepareLimits();
  fetchMock.get(
    LIMITS_GET,
    () => new Promise(resolve => setTimeout(() => resolve(500), 200)),
    { name: 'alert-limits' },
  );
  renderLimitsDashboard(limitsDashboardState({ status: 'failed' }));
  const retry = screen.getByRole('button', { name: 'Retry' });
  retry.focus();

  await userEvent.click(retry);

  await waitFor(() => expect(retry).toHaveClass('ant-btn-loading'));
  expect(retry).toBeInTheDocument();
  expect(retry).toHaveFocus();
  await waitFor(() => expect(retry).not.toHaveClass('ant-btn-loading'));
  expect(retry).toBeInTheDocument();
  expect(retry).toHaveFocus();
  expect(document.activeElement).not.toBe(document.body);
  expect(fetchMock.callHistory.calls('alert-limits')).toHaveLength(1);
});

test('Retry after the limits failed: the limits-failed text stays while they load again and after another failure', async () => {
  prepareLimits();
  fetchMock.get(
    LIMITS_GET,
    () => new Promise(resolve => setTimeout(() => resolve(500), 200)),
    { name: 'alert-limits' },
  );
  const store = renderLimitsDashboard(
    limitsDashboardState({ status: 'failed' }),
  );
  const retry = screen.getByRole('button', { name: 'Retry' });

  await userEvent.click(retry);

  await waitFor(() => expect(retry).toHaveClass('ant-btn-loading'));
  expect(store.getState().timeRangeLimits.status).toBe('loading');
  expect(screen.getByText(LIMITS_FAILED_TEXT)).toBeInTheDocument();
  expect(screen.queryByText(CHARTS_UNCHECKED_TEXT)).not.toBeInTheDocument();
  await waitFor(() => expect(retry).not.toHaveClass('ant-btn-loading'));
  expect(store.getState().timeRangeLimits.status).toBe('failed');
  expect(screen.getByText(LIMITS_FAILED_TEXT)).toBeInTheDocument();
  expect(screen.queryByText(CHARTS_UNCHECKED_TEXT)).not.toBeInTheDocument();
});

test('after a Retry that loads the limits, focus goes to the first time range filter when the bar is open', async () => {
  prepareLimits();
  fetchMock.get(
    LIMITS_GET,
    {
      result: {
        global: NO_RULES,
        dashboard: SPAN_90_DAYS,
        datasets: [],
        timezone: 'UTC',
      },
    },
    { name: 'alert-limits' },
  );
  const title = addFilterTitle();
  try {
    renderLimitsDashboard(
      limitsDashboardState({ status: 'failed', value: 'Last week' }),
    );
    const retry = screen.getByRole('button', { name: 'Retry' });
    retry.focus();
    await userEvent.click(retry);

    await waitFor(() =>
      expect(setDirectPathToChild).toHaveBeenCalledWith([TIME_FILTER]),
    );
    expect(setDirectPathToChild).toHaveBeenCalledTimes(1);
  } finally {
    title.remove();
  }
});

test('a value emptied after load (a dashboard settings save) gets no link sentence; a held chart keeps its own', async () => {
  prepareLimits();
  const store = renderLimitsDashboard(
    limitsDashboardState({ value: 'Last week', fromLink: true }),
  );
  await loadSettled();

  act(() => {
    store.dispatch(
      dataMaskActions.updateDataMask(TIME_FILTER, {
        extraFormData: {},
        filterState: { value: undefined },
      }),
    );
  });
  await waitFor(() =>
    expect(
      checkedTimeRanges().some(ranges => ranges.includes('No filter')),
    ).toBe(true),
  );
  await pause();
  expect(screen.queryByText(/This link opened/)).not.toBeInTheDocument();

  const unbounded = {
    signature: '{}',
    status: 'unbounded',
    failures: [
      {
        ...SPAN_FAILURE,
        reason: 'UNBOUNDED_RANGE',
        rule: null,
        limit: null,
        range: { ...SPAN_FAILURE.range, since: null, until: null },
      },
    ],
    attribution: { filterId: null, filterValue: null, chart: true },
  };
  act(() => {
    store.dispatch(holdChart(unbounded));
  });

  expect(
    await screen.findByText(
      'This chart requires a bounded time range. Ask a dashboard editor to add or scope a time range filter.',
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText(/This link opened/)).not.toBeInTheDocument();
  expect(store.getState().timeRangeLimits.charts[5].status).toBe('unbounded');
});

test("a failed range lookup for the filter's value raises no dashboard alert while the charts run", async () => {
  prepareLimits();
  fetchMock.removeRoute('alert-time-range');
  mockNamedTimeRangeCheck('alert-time-range', { status: 503 });
  renderLimitsDashboard(
    limitsDashboardState({
      value: 'Last week',
      holds: { 5: { signature: '{}', status: 'queried' } },
    }),
  );
  await loadSettled();

  expect(
    screen.queryByText(
      'Time range limits could not be loaded. Queries are paused to protect the database.',
    ),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByTestId('time-range-limits-alert'),
  ).not.toBeInTheDocument();
});

test('a value cleared after the loaded value was changed gets no link sentence, even when it matches the loaded value', async () => {
  prepareLimits();
  const store = renderLimitsDashboard(
    limitsDashboardState({ value: 'No filter', fromLink: true }),
  );
  expect(
    await screen.findByText(
      'This link opened a time range with no start or end date.',
    ),
  ).toBeInTheDocument();

  act(() => {
    store.dispatch(
      dataMaskActions.updateDataMask(TIME_FILTER, {
        extraFormData: { time_range: 'Last week' },
        filterState: { value: 'Last week' },
      }),
    );
  });
  await waitFor(() =>
    expect(screen.queryByText(/This link opened/)).not.toBeInTheDocument(),
  );

  act(() => {
    store.dispatch(
      dashboardInfoChanged({
        metadata: store.getState().dashboardInfo.metadata,
      }),
    );
    store.dispatch(
      dataMaskActions.updateDataMask(TIME_FILTER, {
        extraFormData: {},
        filterState: { value: undefined },
      }),
    );
  });
  await pause();
  expect(screen.queryByText(/This link opened/)).not.toBeInTheDocument();
});

// What `hydrateWithState` dispatches when Try again loads the saved state. The
// mock of the hydrate module above keeps the data mask reducer from seeing
// HYDRATE_DASHBOARD in this file, so its result is set in the same batch.
function hydrateSavedState(
  store: ReturnType<typeof renderLimitsDashboard>,
  value: string,
) {
  const state = store.getState();
  act(() => {
    store.dispatch({
      type: 'HYDRATE_DASHBOARD',
      data: {
        dashboardInfo: state.dashboardInfo,
        dashboardState: state.dashboardState,
        dashboardLayout: state.dashboardLayout,
        dashboardFilters: state.dashboardFilters,
        nativeFilters: state.nativeFilters,
        sliceEntities: state.sliceEntities,
        charts: state.charts,
        dataMask: {},
        linkTimeFilters: { [TIME_FILTER]: value },
      },
    });
    store.dispatch(
      dataMaskActions.updateDataMask(TIME_FILTER, {
        extraFormData: { time_range: value },
        filterState: { value },
      }),
    );
  });
}

test.each(['permalink', 'native_filters_key'])(
  'Try again on a %s that failed at load: the saved range it restores gets the link sentence',
  async () => {
    prepareLimits();
    const store = renderLimitsDashboard(
      limitsDashboardState({ value: 'Last week' }),
    );
    await loadSettled();
    expect(screen.queryByText(LINK_ALERT_TEXT)).not.toBeInTheDocument();

    hydrateSavedState(store, 'Last year');

    expect(store.getState().dataMask[TIME_FILTER].filterState?.value).toBe(
      'Last year',
    );
    expect(await screen.findByText(LINK_ALERT_TEXT)).toBeInTheDocument();
  },
);

const EARLIEST_2_YEARS = checkBound(
  '2024-10-30T00:00:00',
  'Oct 30, 2024 (2 years ago)',
  'Before the earliest start allowed (Oct 30, 2024)',
);
const SPAN_1_YEAR = checkLimit('global', 1, 'P1Y', '1 year');
const ADMIN_LIMITS_ANSWER: CheckAnswer = {
  limits: {
    earliest_start: EARLIEST_2_YEARS,
    today_span: SPAN_1_YEAR,
    use_last: {
      value: 'DATEADD(DATETIME("today"), -1, year) : today',
      label: '1 year',
    },
    line_parts: 'up to 1 year, within the last 2 years',
    line: 'Admin limit: up to 1 year, within the last 2 years.',
  },
  ranges: {
    'Last week': {
      since: '2026-10-23T00:00:00',
      until: '2026-10-30T00:00:00',
    },
  },
};
const SPAN_90_ANSWER: CheckAnswer = {
  limits: {
    earliest_start: EARLIEST_2_YEARS,
    today_span: SPAN_90,
    use_last: {
      value: 'DATEADD(DATETIME("today"), -90, day) : today',
      label: '90 days',
    },
    line_parts: 'up to 90 days, within the last 2 years',
    line: 'Time range limit: up to 90 days, within the last 2 years.',
  },
  ranges: {
    'Last year': {
      since: '2025-10-30T00:00:00',
      until: '2026-10-30T00:00:00',
      failures: [spanFailure(SPAN_90, '365 days', '2026-08-01T00:00:00')],
    },
    'DATEADD(DATETIME("today"), -90, day) : today': {
      since: '2026-08-01T00:00:00',
      until: '2026-10-30T00:00:00',
    },
  },
};
// The editor notice tests' answer: the 90 day dashboard span, or the admin's.
const noticeAnswer = (request: CheckRequest): CheckAnswer =>
  request.levels.some(
    level => level.source === 'dashboard' && level.policy?.max_span,
  )
    ? SPAN_90_ANSWER
    : ADMIN_LIMITS_ANSWER;
const NOTICE_PUT = 'glob:*/api/v1/time_range_limits/notice/';
const NOTICE_GLOBAL = {
  ...NO_RULES,
  max_span: { quantity: 1, time_grain: 'P1Y' },
  max_look_back: { quantity: 2, time_grain: 'P1Y' },
};
const TURNED_ON_TEXT =
  'Your admin turned on time range limits: up to 1 year, within the last 2 years.';
const TIGHTENED_TEXT =
  'Your admin changed time range limits: up to 1 year, within the last 2 years.';

const LIMITS_TEXT = 'up to 1 year, within the last 2 years';

const noticeState = (
  editorNotice: { kind: string; limits_text?: string } | null = {
    kind: 'turned_on',
    limits_text: LIMITS_TEXT,
  },
  overrides: Parameters<typeof limitsDashboardState>[0] = {},
) =>
  limitsDashboardState({
    value: 'Last week',
    dashboard: NO_RULES,
    global: NOTICE_GLOBAL,
    editorNotice,
    linkTimeFilters: null,
    ...overrides,
  });

const chartHold = {
  5: {
    signature: '{}',
    status: 'invalid',
    failures: [SPAN_FAILURE],
    attribution: { filterId: null, filterValue: null, chart: true },
  },
};

function prepareNotice(status: number | object = {}) {
  prepareLimits(noticeAnswer);
  fetchMock.put(NOTICE_PUT, status, { name: 'notice-put' });
}

function withSearch(search: string, run: () => Promise<void>) {
  const before = window.location.href;
  window.history.pushState({}, '', `/superset/dashboard/1/${search}`);
  return run().finally(() => window.history.pushState({}, '', before));
}

function focusOutside() {
  const outside = document.createElement('input');
  document.body.appendChild(outside);
  outside.focus();
  return outside;
}

const follows = (first: Element, second: Element) =>
  Boolean(
    first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING,
  );

afterEach(() => {
  fetchMock.removeRoute('notice-put');
  (Alert as unknown as jest.Mock).mockClear();
});

test('an editor sees the turned-on notice right after the time range limits alert; neither takes focus', async () => {
  prepareNotice();
  const outside = focusOutside();
  try {
    renderLimitsDashboard(
      noticeState(
        { kind: 'turned_on', limits_text: LIMITS_TEXT },
        { holds: chartHold },
      ),
    );

    const notice = await screen.findByTestId('time-range-limits-editor-notice');
    expect(notice).toHaveTextContent(TURNED_ON_TEXT);
    expect(notice).toHaveAttribute('role', 'alert');
    expect(
      within(notice).getByRole('button', { name: 'Got it' }),
    ).toBeInTheDocument();
    expect(within(notice).queryByRole('link')).toBeNull();
    const limitsAlert = await screen.findByTestId('time-range-limits-alert');
    expect(limitsAlert.nextElementSibling).toBe(notice);
    const info = (Alert as unknown as jest.Mock).mock.calls
      .map(([props]) => props)
      .filter(props => props.type === 'info')
      .at(-1);
    expect(info).toMatchObject({ closable: false, showIcon: true });
    expect(info.icon).toBeTruthy();
    expect(info.css).toBeUndefined();
    expect(info.style).toBeUndefined();
    await new Promise(resolve => setTimeout(resolve, 200));
    expect(outside).toHaveFocus();
  } finally {
    outside.remove();
  }
});

test('the notice sits before the empty-dashboard state', async () => {
  prepareNotice();
  renderLimitsDashboard(
    noticeState(
      { kind: 'turned_on', limits_text: LIMITS_TEXT },
      { emptyGrid: true },
    ),
  );

  const notice = await screen.findByTestId('time-range-limits-editor-notice');
  const empty = screen.getByText('There are no charts added to this dashboard');
  expect(follows(notice, empty)).toBe(true);
  expect(follows(notice, document.querySelector('.dashboard-content')!)).toBe(
    true,
  );
});

test('no focus move when the notice appears alone', async () => {
  prepareNotice();
  const outside = focusOutside();
  try {
    renderLimitsDashboard(noticeState());
    expect(await screen.findByText(TURNED_ON_TEXT)).toBeInTheDocument();
    await new Promise(resolve => setTimeout(resolve, 200));
    expect(outside).toHaveFocus();
  } finally {
    outside.remove();
  }
});

test('the tightened notice has its own sentence', async () => {
  prepareNotice();
  renderLimitsDashboard(
    noticeState({ kind: 'tightened', limits_text: LIMITS_TEXT }),
  );

  expect(await screen.findByText(TIGHTENED_TEXT)).toBeInTheDocument();
  expect(screen.queryByText(TURNED_ON_TEXT)).not.toBeInTheDocument();
});

test('no notice when the payload has none', async () => {
  prepareNotice();
  renderLimitsDashboard(noticeState(null));
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('alert-time-range')).not.toHaveLength(0),
  );
  expect(
    screen.queryByTestId('time-range-limits-editor-notice'),
  ).not.toBeInTheDocument();
});

test('"Dashboard properties" comes before "Got it", acknowledges the notice and opens Dashboard properties at the time range limits section in edit mode', async () => {
  prepareNotice();
  const store = renderLimitsDashboard(noticeState());
  const notice = await screen.findByTestId('time-range-limits-editor-notice');
  const properties = within(notice).getByRole('button', {
    name: 'Dashboard properties',
  });
  const gotIt = within(notice).getByRole('button', { name: 'Got it' });
  expect(follows(properties, gotIt)).toBe(true);

  await userEvent.click(properties);

  expect(screen.queryByText(TURNED_ON_TEXT)).not.toBeInTheDocument();
  const modal = await screen.findByTestId('properties-edit-modal');
  expect(
    await within(modal).findByRole('tab', { name: /^Time range limits/ }),
  ).toHaveAttribute('aria-expanded', 'true');
  expect(store.getState().dashboardState.editMode).toBe(true);
  expect(store.getState().dashboardState.propertiesModalSection).toBeNull();
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('notice-put')).toHaveLength(1),
  );
});

test.each([
  ['without edit permission', { dash_edit_perm: false }],
  ['on an externally managed dashboard', { is_managed_externally: true }],
])(
  'no "Dashboard properties" button %s; "Got it" stays',
  async (_name, info) => {
    prepareNotice();
    const base = noticeState();
    renderLimitsDashboard({
      ...base,
      dashboardInfo: { ...base.dashboardInfo, ...info },
    });
    const notice = await screen.findByTestId('time-range-limits-editor-notice');

    expect(
      within(notice).getByRole('button', { name: 'Got it' }),
    ).toBeInTheDocument();
    expect(
      within(notice).queryByRole('button', { name: 'Dashboard properties' }),
    ).not.toBeInTheDocument();
  },
);

test('flag off: no notice and no PUT', async () => {
  prepareNotice();
  window.featureFlags = {};
  renderLimitsDashboard(noticeState());

  expect(
    screen.queryByTestId('time-range-limits-editor-notice'),
  ).not.toBeInTheDocument();
  expect(screen.queryByText(TURNED_ON_TEXT)).not.toBeInTheDocument();
  expect(fetchMock.callHistory.calls('notice-put')).toHaveLength(0);
});

test.each([
  ['report mode', '?standalone=3'],
  ['standalone=1', '?standalone=1'],
  ['standalone=2', '?standalone=2'],
])('no notice in %s (reports and embedded views)', async (_name, search) => {
  prepareNotice();
  await withSearch(search, async () => {
    renderLimitsDashboard(noticeState());
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('alert-time-range')).not.toHaveLength(
        0,
      ),
    );
    expect(screen.queryByText(TURNED_ON_TEXT)).not.toBeInTheDocument();
  });
});

test('"Got it" sends one PUT and hides the notice; focus goes to the first button of the time range limits alert', async () => {
  prepareNotice();
  const title = addFilterTitle();
  try {
    renderLimitsDashboard(
      noticeState(
        { kind: 'turned_on', limits_text: LIMITS_TEXT },
        { value: 'Last year', dashboard: SPAN_90_DAYS },
      ),
      { filtersOpen: false },
    );
    const useLast = await screen.findByRole('button', {
      name: 'Use last 90 days',
    });
    const gotIt = await screen.findByRole('button', { name: 'Got it' });

    await userEvent.click(gotIt);

    expect(screen.queryByText(TURNED_ON_TEXT)).not.toBeInTheDocument();
    await waitFor(() => expect(useLast).toHaveFocus());
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('notice-put')).toHaveLength(1),
    );
    expect(fetchMock.callHistory.calls('notice-put')[0].options.method).toBe(
      'put',
    );
  } finally {
    title.remove();
  }
});

test('after "Got it" with a time range limits alert without buttons, focus goes to the first focusable element of the dashboard content', async () => {
  prepareNotice();
  renderLimitsDashboard(
    noticeState(
      { kind: 'turned_on', limits_text: LIMITS_TEXT },
      { holds: chartHold },
    ),
  );
  const limitsAlert = await screen.findByTestId('time-range-limits-alert');
  expect(within(limitsAlert).queryByRole('button')).toBeNull();
  const content = document.querySelector<HTMLElement>('.dashboard-content')!;
  const panel = within(content).getByRole('tabpanel');

  await userEvent.click(await screen.findByRole('button', { name: 'Got it' }));

  await waitFor(() => expect(panel).toHaveFocus());
  expect(limitsAlert).not.toContainElement(
    document.activeElement as HTMLElement,
  );
});

test('after "Got it" with no time range limits alert, focus goes to the first focusable element of the dashboard content', async () => {
  prepareNotice();
  renderLimitsDashboard(noticeState());
  const content = document.querySelector<HTMLElement>('.dashboard-content')!;
  // The grid's tab panel (tabindex 0) is the content's first focusable node.
  const panel = within(content).getByRole('tabpanel');
  expect(panel).toHaveAttribute('tabindex', '0');

  await userEvent.click(await screen.findByRole('button', { name: 'Got it' }));

  await waitFor(() => expect(panel).toHaveFocus());
  expect(screen.queryByText(TURNED_ON_TEXT)).not.toBeInTheDocument();
});

test('after "Got it" with nothing focusable in the content, focus goes to the edit button, never the page body', async () => {
  prepareNotice();
  const edit = document.createElement('button');
  // No `data-test` here: production builds strip it, so the focus lookup has to
  // work from the class alone.
  edit.className = 'edit-dashboard-button';
  document.body.appendChild(edit);
  try {
    renderLimitsDashboard(noticeState());
    const content = document.querySelector('.dashboard-content')!;
    content
      .querySelectorAll('button, [href], input, select, textarea, [tabindex]')
      .forEach(node => node.remove());

    await userEvent.click(
      await screen.findByRole('button', { name: 'Got it' }),
    );

    await waitFor(() => expect(edit).toHaveFocus());
    expect(document.activeElement).not.toBe(document.body);
  } finally {
    edit.remove();
  }
});

test('a failed PUT still hides the notice for the page, also through a refetch', async () => {
  prepareNotice(500);
  fetchMock.get(
    LIMITS_GET,
    {
      result: {
        global: NOTICE_GLOBAL,
        dashboard: NO_RULES,
        datasets: [],
        timezone: 'UTC',
        editor_notice: { kind: 'turned_on', limits_text: LIMITS_TEXT },
      },
    },
    { name: 'alert-limits' },
  );
  const store = renderLimitsDashboard(noticeState());

  await userEvent.click(await screen.findByRole('button', { name: 'Got it' }));
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('notice-put')).toHaveLength(1),
  );
  expect(screen.queryByText(TURNED_ON_TEXT)).not.toBeInTheDocument();

  await act(async () => {
    await store.dispatch(fetchTimeRangeLimits(LIMITS_DASHBOARD_ID) as never);
  });

  expect(fetchMock.callHistory.calls('alert-limits')).toHaveLength(1);
  expect(store.getState().timeRangeLimits.payload.editor_notice).toEqual({
    kind: 'turned_on',
    limits_text: LIMITS_TEXT,
  });
  expect(screen.queryByText(TURNED_ON_TEXT)).not.toBeInTheDocument();
  expect(fetchMock.callHistory.calls('notice-put')).toHaveLength(1);
});

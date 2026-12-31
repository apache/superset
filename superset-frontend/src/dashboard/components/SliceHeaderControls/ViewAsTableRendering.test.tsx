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

// SliceHeaderControls.test.tsx mocks DataTablesPane's ResultsPaneOnDashboard
// entirely, which lets every test there confirm the *permission gating* and
// the *verbose_map computed for it* -- but none of them render the real
// grid. That leaves the actual "View as table" render path -- the thing
// apache/superset#41268 reports as silently broken for an embedded/guest-ish
// role -- with no coverage. This file renders the real ResultsPaneOnDashboard
// (no DataTablesPane mock) so the permission check, the chart-data fetch,
// and the grid render are exercised end to end, the same way a user
// clicking "View as table" would hit them.
import {
  act,
  createStore,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { FeatureFlag, VizType } from '@superset-ui/core';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import mockState from 'spec/fixtures/mockState';
import reducerIndex from 'spec/helpers/reducerIndex';
import { cachedSupersetGet } from 'src/utils/cachedSupersetGet';
import {
  chartRenderingFailed,
  chartUpdateFailed,
  chartUpdateStarted,
  chartUpdateStopped,
  chartUpdateSucceeded,
  getChartDataRequest,
  triggerQuery,
} from 'src/components/Chart/chartAction';
import { chart as initialChart } from 'src/components/Chart/chartReducer';
import SliceHeaderControls, { SliceHeaderControlsProps } from '.';

jest.mock('src/utils/cachedSupersetGet');
jest.mock('src/components/Chart/chartAction', () => ({
  ...jest.requireActual('src/components/Chart/chartAction'),
  getChartDataRequest: jest.fn(),
}));
jest.mock('src/utils/downloadAsImage', () =>
  jest.fn(() => jest.fn().mockResolvedValue(undefined)),
);
jest.mock('src/utils/downloadAsPdf', () =>
  jest.fn(() => jest.fn().mockResolvedValue(undefined)),
);

const mockCachedSupersetGet = cachedSupersetGet as jest.MockedFunction<
  typeof cachedSupersetGet
>;
const mockGetChartDataRequest = getChartDataRequest as jest.MockedFunction<
  typeof getChartDataRequest
>;

const SLICE_ID = 27;
const DATASOURCE_ID = 58;

// Mirrors the chart from apache/superset#41268: a count grouped by a
// dimension, with a `contribution` post-processing column -- and the exact
// colnames/coltypes/data/rowcount the reporter captured from the API.
const createProps = () =>
  ({
    addDangerToast: jest.fn(),
    addSuccessToast: jest.fn(),
    exploreChart: jest.fn(),
    exportCSV: jest.fn(),
    exportFullCSV: jest.fn(),
    exportXLSX: jest.fn(),
    exportFullXLSX: jest.fn(),
    exportPivotExcel: jest.fn(),
    forceRefresh: jest.fn(),
    handleToggleFullSize: jest.fn(),
    toggleExpandSlice: jest.fn(),
    logEvent: jest.fn(),
    slice: {
      slice_id: SLICE_ID,
      slice_url: `/explore/?form_data=%7B%22slice_id%22%3A%20${SLICE_ID}%7D`,
      slice_name: 'Patients by specialty',
      slice_description: '',
      form_data: {
        adhoc_filters: [],
        color_scheme: 'supersetColors',
        datasource: `${DATASOURCE_ID}__table`,
        groupby: ['speciality'],
        metrics: ['COUNT(id)'],
        post_processing: [
          {
            operation: 'contribution',
            options: {
              columns: ['COUNT(id)'],
              rename_columns: ['COUNT(id)__contribution'],
            },
          },
        ],
        row_limit: 10000,
        slice_id: SLICE_ID,
        time_range: 'No filter',
        url_params: {},
        viz_type: VizType.Table,
      },
      viz_type: VizType.Table,
      datasource: `${DATASOURCE_ID}__table`,
      description: '',
      description_markeddown: '',
      modified: '<span class="no-wrap">22 hours ago</span>',
      changed_on: 1617143411523,
      editors: [],
    },
    isCached: [false],
    isExpanded: false,
    cachedDttm: [''],
    updatedDttm: 1617213803803,
    supersetCanExplore: false,
    supersetCanDownload: true,
    componentId: 'CHART-fYo7IyvKZQ',
    dashboardId: 26,
    isFullSize: false,
    chartStatus: 'rendered',
    showControls: true,
    supersetCanShare: true,
    formData: {
      slice_id: SLICE_ID,
      datasource: `${DATASOURCE_ID}__table`,
      viz_type: VizType.Table,
      groupby: ['speciality'],
      metrics: ['COUNT(id)'],
      row_limit: 10000,
    },
    exploreUrl: '/explore',
    defaultOpen: true,
  }) as SliceHeaderControlsProps;

// A role with the reporter's exact permission shape: `can_view_chart_as_table`
// and `can_get_drill_info`, but not `can_explore` (they granted
// `can_explore_json` on Superset, a different permission that does not
// satisfy `canExplore` in usePermissions).
const EMBED_LIKE_ROLE = {
  Gamma: [
    ['can_view_chart_as_table', 'Dashboard'],
    ['can_get_drill_info', 'Dataset'],
    ['can_drill', 'Dashboard'],
    ['can_samples', 'Datasource'],
  ],
};

const createDashboardStore = () =>
  createStore(
    {
      ...mockState,
      charts: { [SLICE_ID]: { ...initialChart, id: SLICE_ID } },
      user: {
        ...mockState.user,
        roles: EMBED_LIKE_ROLE,
      },
    },
    reducerIndex,
  );

const renderWrapper = (
  props: SliceHeaderControlsProps = createProps(),
  store = createDashboardStore(),
) =>
  render(<SliceHeaderControls {...props} />, {
    useRouter: true,
    store,
  });

const openViewAsTable = async () => {
  await userEvent.click(screen.getByRole('button', { name: 'More Options' }));
  await userEvent.click(screen.getByTestId('view-query-menu-item'));
};

const createResult = (counts: Record<string, number>, isCached = false) => ({
  colnames: ['speciality', 'COUNT(id)'],
  coltypes: [1, 0],
  data: Object.entries(counts).map(([speciality, count]) => ({
    speciality,
    'COUNT(id)': count,
  })),
  rowcount: Object.keys(counts).length,
  is_cached: isCached || null,
});

// What the server answers when the pane requests the rows itself
const mockResultsRequest = (counts: Record<string, number>) =>
  mockGetChartDataRequest.mockResolvedValue({
    response: new Response(),
    json: { result: [createResult(counts)] },
  });

const startQuery = () =>
  chartUpdateStarted(new AbortController(), createProps().formData, SLICE_ID);

beforeAll(() => {
  setupAGGridModules();
});

beforeEach(() => {
  (global as any).featureFlags = {
    [FeatureFlag.DrillToDetail]: false,
  };
  mockCachedSupersetGet.mockReset();
  mockGetChartDataRequest.mockReset();
});

test('"View as table" renders the actual rows and headers for a view-as-table-only role', async () => {
  // Post-#43719 drill_info shape: metrics are present (pre-#43719 the
  // schema had no metrics field at all), labels equal to the raw names
  // here -- same as the reporter's dataset, which never set custom labels.
  mockCachedSupersetGet.mockResolvedValue({
    response: {} as Response,
    json: {
      result: {
        columns: [{ column_name: 'speciality', verbose_name: null }],
        metrics: [{ metric_name: 'COUNT(id)', verbose_name: null }],
      },
    },
  } as any);
  mockGetChartDataRequest.mockResolvedValue({
    json: {
      result: [
        {
          colnames: ['speciality', 'COUNT(id)', 'COUNT(id)__contribution'],
          coltypes: [1, 0, 0],
          data: [
            {
              speciality: 'Dental',
              'COUNT(id)': 100,
              'COUNT(id)__contribution': 0.2,
            },
            {
              speciality: 'ENT',
              'COUNT(id)': 100,
              'COUNT(id)__contribution': 0.2,
            },
            {
              speciality: 'Eye',
              'COUNT(id)': 100,
              'COUNT(id)__contribution': 0.2,
            },
            {
              speciality: 'Heart',
              'COUNT(id)': 100,
              'COUNT(id)__contribution': 0.2,
            },
            {
              speciality: 'Tech',
              'COUNT(id)': 100,
              'COUNT(id)__contribution': 0.2,
            },
          ],
          rowcount: 5,
          sql_rowcount: 5,
        },
      ],
    },
  } as any);

  renderWrapper();
  await openViewAsTable();

  // The row count label is a plain React-rendered span, not subject to
  // ag-grid's row virtualization, so it is the most reliable signal that
  // `useResultsPane` actually resolved with 5 rows rather than getting
  // stuck in its loading state (#41268's reported symptom) or landing on
  // the error/empty-results branches. Re-renders can swap ag-grid's
  // columnDefs, so this re-queries fresh on every attempt via `waitFor`
  // rather than reusing a node handle from an earlier `findByText` that a
  // later re-render could detach.
  await waitFor(() => {
    expect(screen.getByText('5 rows')).toBeVisible();
    expect(screen.queryByTestId('loading-indicator')).not.toBeInTheDocument();
    expect(
      screen.queryByText('Failed to load results'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('No results were returned for this query'),
    ).not.toBeInTheDocument();
  });

  // The grid itself must have actually received the fetched rows. ag-grid
  // virtualizes row rendering based on measured container height, which
  // jsdom (no real layout engine) reports as 0 inside this resizable modal,
  // so the cells it does render are not reliably `toBeVisible()` here --
  // but they must still be in the document with the right text.
  await waitFor(() => {
    expect(screen.getByText('Dental')).toBeInTheDocument();
    expect(screen.getByText('ENT')).toBeInTheDocument();
    expect(screen.getByText('Eye')).toBeInTheDocument();
    expect(screen.getByText('Heart')).toBeInTheDocument();
    expect(screen.getByText('Tech')).toBeInTheDocument();
  });

  // With no `collabels` in the response, headers fall back to the raw
  // column names.
  await waitFor(() => {
    expect(screen.getAllByText('speciality').length).toBeGreaterThan(0);
    expect(screen.getAllByText('COUNT(id)').length).toBeGreaterThan(0);
  });
});

test('"View as table" does not get stuck loading when drill_info 403s for a view-as-table-only role', async () => {
  mockCachedSupersetGet.mockRejectedValue(
    new Error('403: Forbidden (simulated)'),
  );
  mockGetChartDataRequest.mockResolvedValue({
    json: {
      result: [
        {
          colnames: ['speciality', 'COUNT(id)'],
          coltypes: [1, 0],
          data: [{ speciality: 'Dental', 'COUNT(id)': 100 }],
          rowcount: 1,
        },
      ],
    },
  } as any);

  renderWrapper();
  await openViewAsTable();

  // Even if drill_info fails, the chart-data fetch should still resolve and
  // the grid should still render using raw column names -- a failure here
  // (e.g. a stuck spinner) would mean the drill_info request's rejection is
  // somehow propagating into the results fetch rather than staying
  // contained to the verbose-map fallback.
  await waitFor(() => expect(mockGetChartDataRequest).toHaveBeenCalledTimes(1));
  await waitFor(() => {
    expect(screen.getByText('1 row')).toBeVisible();
    expect(screen.queryByTestId('loading-indicator')).not.toBeInTheDocument();
    expect(screen.getByText('Dental')).toBeInTheDocument();
  });
});

test('"View as table" shows the data the chart loaded and follows its refreshes', async () => {
  mockResultsRequest({ Dental: 111 });
  const store = createDashboardStore();
  store.dispatch(startQuery());
  store.dispatch(
    chartUpdateSucceeded([createResult({ Dental: 111 })], SLICE_ID),
  );
  renderWrapper(createProps(), store);
  await openViewAsTable();
  await waitFor(() => expect(screen.getByText('111')).toBeInTheDocument());

  // The open table keeps its rows until the chart has the new ones.
  act(() => {
    store.dispatch(startQuery());
  });
  expect(screen.getByText('111')).toBeInTheDocument();

  act(() => {
    store.dispatch(
      chartUpdateSucceeded([createResult({ Dental: 555 })], SLICE_ID),
    );
  });
  await waitFor(() => expect(screen.getByText('555')).toBeInTheDocument());
  expect(screen.queryByText('111')).not.toBeInTheDocument();
  expect(mockGetChartDataRequest).not.toHaveBeenCalled();
});

test('"View as table" waits for a running chart query instead of showing the previous data', async () => {
  mockResultsRequest({ Dental: 111 });
  const store = createDashboardStore();
  store.dispatch(
    chartUpdateSucceeded([createResult({ Dental: 111 })], SLICE_ID),
  );
  store.dispatch(startQuery());
  renderWrapper(createProps(), store);
  await openViewAsTable();
  expect(await screen.findByTestId('loading-indicator')).toBeInTheDocument();

  act(() => {
    store.dispatch(
      chartUpdateSucceeded([createResult({ Dental: 555 })], SLICE_ID),
    );
  });
  await waitFor(() => expect(screen.getByText('555')).toBeInTheDocument());
  expect(mockGetChartDataRequest).not.toHaveBeenCalled();
});

test('"View as table" shows the data of a chart that could not be drawn', async () => {
  mockResultsRequest({ Dental: 111 });
  const store = createDashboardStore();
  store.dispatch(startQuery());
  store.dispatch(
    chartUpdateSucceeded([createResult({ Dental: 555 })], SLICE_ID),
  );
  store.dispatch(chartRenderingFailed('Unknown chart type', SLICE_ID, null));
  renderWrapper(createProps(), store);
  await openViewAsTable();

  await waitFor(() => expect(screen.getByText('555')).toBeInTheDocument());
  expect(mockGetChartDataRequest).not.toHaveBeenCalled();
});

// A stopped or waiting chart still holds the response of an earlier query,
// which can belong to other filters; a failed one holds an error.
test.each([
  ['was stopped', chartUpdateStopped(SLICE_ID)],
  ['waits for a valid time range', triggerQuery(true, SLICE_ID)],
  [
    'could not load its data',
    chartUpdateFailed([{ error: 'Timeout' }], SLICE_ID),
  ],
])(
  '"View as table" requests the rows itself when the chart %s',
  async (_, action) => {
    mockResultsRequest({ Dental: 555 });
    const store = createDashboardStore();
    store.dispatch(startQuery());
    store.dispatch(
      chartUpdateSucceeded([createResult({ Dental: 111 })], SLICE_ID),
    );
    store.dispatch(action);
    renderWrapper(createProps(), store);
    await openViewAsTable();

    await waitFor(() => expect(screen.getByText('555')).toBeInTheDocument());
    expect(screen.queryByText('111')).not.toBeInTheDocument();
    expect(mockGetChartDataRequest).toHaveBeenCalledTimes(1);
    expect(mockGetChartDataRequest).toHaveBeenCalledWith(
      expect.objectContaining({ force: false }),
    );
  },
);

type ResultsResponse = Awaited<ReturnType<typeof getChartDataRequest>>;

test.each([
  [
    'finishes',
    (resolve: (response: ResultsResponse) => void) =>
      resolve({
        response: new Response(),
        json: { result: [createResult({ Dental: 111 })] },
      }),
  ],
  [
    'fails',
    (_: unknown, reject: (error: Error) => void) =>
      reject(new Error('Too slow')),
  ],
])(
  '"View as table" keeps the refreshed data when its own earlier request %s late',
  async (_, settle) => {
    let settleRequest = () => {};
    mockGetChartDataRequest.mockImplementation(
      () =>
        new Promise((resolve, reject) => {
          settleRequest = () => settle(resolve, reject);
        }),
    );
    const store = createDashboardStore();
    store.dispatch(startQuery());
    store.dispatch(chartUpdateStopped(SLICE_ID));
    renderWrapper(createProps(), store);
    await openViewAsTable();
    await waitFor(() =>
      expect(mockGetChartDataRequest).toHaveBeenCalledTimes(1),
    );

    act(() => {
      store.dispatch(startQuery());
    });
    act(() => {
      store.dispatch(
        chartUpdateSucceeded([createResult({ Dental: 555 })], SLICE_ID),
      );
    });
    await waitFor(() => expect(screen.getByText('555')).toBeInTheDocument());

    await act(async () => {
      settleRequest();
      // Reading the error of a failed request takes a few more ticks.
      await new Promise(resolve => {
        setTimeout(resolve, 0);
      });
    });
    expect(screen.getByText('555')).toBeInTheDocument();
    expect(screen.queryByText('111')).not.toBeInTheDocument();
    expect(mockGetChartDataRequest).toHaveBeenCalledTimes(1);
  },
);

test('"View as table" does not return to rows it requested before the chart loaded newer data', async () => {
  mockResultsRequest({ Dental: 111 });
  const store = createDashboardStore();
  store.dispatch(startQuery());
  store.dispatch(chartUpdateStopped(SLICE_ID));
  renderWrapper(createProps(), store);
  await openViewAsTable();
  await waitFor(() => expect(screen.getByText('111')).toBeInTheDocument());

  act(() => {
    store.dispatch(startQuery());
  });
  act(() => {
    store.dispatch(
      chartUpdateSucceeded([createResult({ Dental: 555 })], SLICE_ID),
    );
  });
  await waitFor(() => expect(screen.getByText('555')).toBeInTheDocument());

  // Without usable chart data the table requests its rows again.
  mockResultsRequest({ Dental: 777 });
  act(() => {
    store.dispatch(startQuery());
  });
  act(() => {
    store.dispatch(chartUpdateStopped(SLICE_ID));
  });
  await waitFor(() => expect(screen.getByText('777')).toBeInTheDocument());
  expect(screen.queryByText('111')).not.toBeInTheDocument();
});

test.each([
  ['skips the cache', 'fresh', false],
  ['can use the cache', 'cached', true],
])(
  '"View as table" requests every row of a server-paginated table and %s when the chart has %s data',
  async (_cacheUse, _dataAge, isCached) => {
    mockResultsRequest({ Dental: 555, ENT: 444, Eye: 333 });
    const store = createDashboardStore();
    store.dispatch(startQuery());
    store.dispatch(
      chartUpdateSucceeded(
        [
          // The page on screen and the total number of rows
          createResult({ Dental: 555 }, isCached),
          { colnames: ['rowcount'], coltypes: [0], data: [{ rowcount: 3 }] },
        ],
        SLICE_ID,
      ),
    );
    const props = createProps();
    // The search, sort and filters of the viewer
    const ownState = { searchColumn: 'speciality', searchText: 'E' };
    renderWrapper(
      {
        ...props,
        formData: { ...props.formData, server_pagination: true },
        ownState,
      },
      store,
    );
    await openViewAsTable();

    await waitFor(() => expect(screen.getByText('3 rows')).toBeVisible());
    expect(mockGetChartDataRequest).toHaveBeenCalledTimes(1);
    expect(mockGetChartDataRequest).toHaveBeenCalledWith(
      expect.objectContaining({
        force: !isCached,
        resultType: 'results',
        ownState,
      }),
    );
  },
);

test('"View as table" shows the current page of a Tree mode table that was saved with server pagination', async () => {
  // The results query of Tree mode returns a single page too.
  mockResultsRequest({ Dental: 111 });
  const store = createDashboardStore();
  store.dispatch(startQuery());
  store.dispatch(
    chartUpdateSucceeded(
      [
        createResult({ ENT: 444 }),
        { colnames: ['rowcount'], coltypes: [0], data: [{ rowcount: 2 }] },
      ],
      SLICE_ID,
    ),
  );
  const props = createProps();
  renderWrapper(
    {
      ...props,
      formData: {
        ...props.formData,
        viz_type: 'ag-grid-table',
        query_mode: 'tree',
        server_pagination: true,
      },
    },
    store,
  );
  await openViewAsTable();

  await waitFor(() => expect(screen.getByText('444')).toBeInTheDocument());
  expect(screen.queryByText('111')).not.toBeInTheDocument();
  expect(mockGetChartDataRequest).not.toHaveBeenCalled();
});

test('"View as table" renews the rows of a server-paginated table once per refresh', async () => {
  mockResultsRequest({ Dental: 111 });
  const store = createDashboardStore();
  const loadChart = (count: number) => {
    act(() => {
      store.dispatch(startQuery());
    });
    act(() => {
      store.dispatch(
        chartUpdateSucceeded([createResult({ Dental: count })], SLICE_ID),
      );
    });
  };
  const getForced = () =>
    mockGetChartDataRequest.mock.calls.map(([{ force }]) => force);
  loadChart(111);
  const props = createProps();
  renderWrapper(
    { ...props, formData: { ...props.formData, server_pagination: true } },
    store,
  );
  await openViewAsTable();
  await waitFor(() => expect(screen.getByText('111')).toBeInTheDocument());
  expect(getForced()).toEqual([true]);

  // The first request renewed the rows in the server's cache.
  await userEvent.click(screen.getByText('Close'));
  await waitFor(() =>
    expect(screen.queryByText('111')).not.toBeInTheDocument(),
  );
  await openViewAsTable();
  await waitFor(() => expect(screen.getByText('111')).toBeInTheDocument());
  expect(getForced()).toEqual([true, false]);

  mockResultsRequest({ Dental: 555 });
  loadChart(555);
  await waitFor(() => expect(screen.getByText('555')).toBeInTheDocument());
  expect(getForced()).toEqual([true, false, true]);
});

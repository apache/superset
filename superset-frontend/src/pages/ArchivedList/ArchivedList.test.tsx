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
import thunk from 'redux-thunk';
import createMockStore from 'redux-mock-store';
import fetchMock from 'fetch-mock';
import {
  render,
  screen,
  fireEvent,
  userEvent,
  waitFor,
  within,
  selectOption,
} from 'spec/helpers/testing-library';
import { FeatureFlag, isFeatureEnabled } from '@superset-ui/core';
import { rememberArchivedType } from 'src/utils/softDeleteCopy';
import { MemoryRouter, useLocation, useHistory } from 'react-router-dom';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import ArchivedList from 'src/pages/ArchivedList';

const mockStore = createMockStore([thunk]);
const store = mockStore({});

/** A store whose user holds `can_read` on only the given FAB resources. */
const storeWithReadAccess = (...resources: string[]) =>
  mockStore({
    user: {
      userId: 1,
      username: 'someone',
      permissions: {},
      roles: { Custom: resources.map(resource => ['can_read', resource]) },
    },
  });

const infoEndpoint = 'glob:*/api/v1/chart/_info*';
const listEndpoint = 'glob:*/api/v1/chart/?*';
const restoreEndpoint = 'glob:*/api/v1/chart/*/restore';
const purgeEndpoint = 'glob:*/api/v1/chart/*/purge';
const dashboardInfoEndpoint = 'glob:*/api/v1/dashboard/_info*';
const dashboardListEndpoint = 'glob:*/api/v1/dashboard/?*';
const datasetInfoEndpoint = 'glob:*/api/v1/dataset/_info*';
const datasetListEndpoint = 'glob:*/api/v1/dataset/?*';
const datasetImpactEndpoint = 'glob:*/api/v1/dataset/*/purge-impact';
const datasetPurgeEndpoint = 'glob:*/api/v1/dataset/*/purge';

const buildImpact = (overrides: Record<string, unknown> = {}) => ({
  impact_token: 'v1:reviewed-impact',
  charts: { count: 0, restricted_count: 0, result: [] },
  dashboards: { count: 0, restricted_count: 0, result: [] },
  ...overrides,
});

const buildPositiveImpact = () =>
  buildImpact({
    charts: {
      count: 2,
      restricted_count: 1,
      result: [
        {
          uuid: 'accessible-chart',
          name: 'Revenue chart',
          archived: true,
          url: null,
        },
      ],
    },
    dashboards: {
      count: 1,
      restricted_count: 0,
      result: [
        {
          uuid: 'accessible-dashboard',
          name: 'Executive dashboard',
          archived: false,
          url: '/superset/dashboard/accessible-dashboard/',
        },
      ],
    },
  });

const mockDashboards = [
  { id: 10, uuid: 'dash-uuid-1', dashboard_title: 'Deleted Dashboard One' },
];

const mockDatasets = [
  { id: 20, uuid: 'ds-uuid-1', table_name: 'deleted_table_one' },
];

const mockCharts = [
  {
    id: 1,
    uuid: 'uuid-1',
    slice_name: 'Deleted Chart One',
    changed_by: { first_name: 'Ada', last_name: 'Lovelace' },
    deleted_at: '2026-06-20T10:00:00',
    deleted_at_delta_humanized: '5 weeks ago',
    url: '/explore/?slice_id=1',
  },
  {
    id: 2,
    uuid: 'uuid-2',
    slice_name: 'Deleted Chart Two',
    changed_by: null,
    deleted_at: '2026-06-19T10:00:00',
    deleted_at_delta_humanized: '6 weeks ago',
  },
];

// Register routes for a single test. `restoreStatus` lets a test exercise the
// success path (200) or a failure (e.g. 422/404). Info is registered before the
// list so `_info` requests resolve to it rather than the broader list glob.
// withToasts injects the toast callbacks as props; the harness renders no
// toast container, so the spy is the only way to pin what the user is told.
// The type label for the dataset concept is flag-aware (SEMANTIC_LAYERS →
// "Datasource"); mock the flag reader so tests can exercise both states. The
// default (false for every flag) matches the real test environment, where no
// bootstrap flags are set.
jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(() => false),
}));

const mockAddDangerToast = jest.fn();
const mockAddSuccessToast = jest.fn();
jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default:
    (Component: React.ComponentType<Record<string, unknown>>) =>
    (props: Record<string, unknown>) => (
      <Component
        {...props}
        addDangerToast={mockAddDangerToast}
        addSuccessToast={mockAddSuccessToast}
        addInfoToast={jest.fn()}
        addWarningToast={jest.fn()}
      />
    ),
}));

const mockRoutes = (
  restoreStatus = 200,
  purgeResponse: Parameters<typeof fetchMock.post>[1] = {},
  impactResponse: Parameters<typeof fetchMock.get>[1] = buildPositiveImpact(),
  infoResponses: Partial<
    Record<
      'chart' | 'dashboard' | 'dataset',
      Parameters<typeof fetchMock.get>[1]
    >
  > = {},
) => {
  fetchMock.get(
    infoEndpoint,
    infoResponses.chart ?? { permissions: ['can_read', 'can_write'] },
  );
  fetchMock.get(listEndpoint, { result: mockCharts, count: mockCharts.length });
  fetchMock.post(restoreEndpoint, restoreStatus === 200 ? {} : restoreStatus);
  fetchMock.post(purgeEndpoint, purgeResponse);
  fetchMock.get(
    dashboardInfoEndpoint,
    infoResponses.dashboard ?? { permissions: ['can_read', 'can_write'] },
  );
  fetchMock.get(dashboardListEndpoint, {
    result: mockDashboards,
    count: mockDashboards.length,
  });
  fetchMock.get(
    datasetInfoEndpoint,
    infoResponses.dataset ?? { permissions: ['can_read', 'can_write'] },
  );
  fetchMock.get(datasetListEndpoint, {
    result: mockDatasets,
    count: mockDatasets.length,
  });
  fetchMock.get(datasetImpactEndpoint, impactResponse);
  fetchMock.post(datasetPurgeEndpoint, purgeResponse);
};

const LocationProbe = () => (
  <output data-test="archive-location">{useLocation().search}</output>
);

function HistoryButtons() {
  const history = useHistory();
  return (
    <>
      <button type="button" onClick={() => history.goBack()}>
        History Back
      </button>
      <button type="button" onClick={() => history.goForward()}>
        History Forward
      </button>
    </>
  );
}

const renderArchivedList = (withStore = store, entry = '/archived/') =>
  render(
    <MemoryRouter initialEntries={[entry]}>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <ArchivedList />
        <LocationProbe />
        <HistoryButtons />
      </QueryParamProvider>
    </MemoryRouter>,
    { useRedux: true, store: withStore },
  );

beforeEach(() => {
  localStorage.clear();
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
  mockAddDangerToast.mockClear();
  mockAddSuccessToast.mockClear();
});

afterEach(() => {
  // The flag mock is shared module state; restore the environment default so a
  // flag-flipping test that dies mid-body (e.g. by Jest timeout) cannot leak
  // SEMANTIC_LAYERS into whichever test runs next.
  (isFeatureEnabled as jest.Mock).mockImplementation(() => false);
});

test('renders archived rows with Name and Type columns', async () => {
  mockRoutes();
  renderArchivedList();

  expect(await screen.findByTestId('archived-list-view')).toBeInTheDocument();
  expect(screen.getByText('Recently Archived')).toBeInTheDocument();
  expect(await screen.findByText('Deleted Chart One')).toBeInTheDocument();
  expect(screen.getByText('Deleted Chart Two')).toBeInTheDocument();
  // Name + Type column headers render.
  expect(screen.getAllByText('Name').length).toBeGreaterThan(0);
  expect(screen.getAllByText('Type').length).toBeGreaterThan(0);
});

test('issues the deleted-only baseline filter on the list request', async () => {
  mockRoutes();
  renderArchivedList();

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(/chart\/\?q/);
    expect(calls.length).toBeGreaterThanOrEqual(1);
    expect(calls[0].url).toContain('col:id,opr:chart_deleted_state,value:only');
  });
});

test.each([
  { resource: 'chart', label: 'Chart', name: 'Deleted Chart One' },
  { resource: 'dashboard', label: 'Dashboard', name: 'Deleted Dashboard One' },
  { resource: 'dataset', label: 'Dataset', name: 'deleted_table_one' },
])(
  'read-only $label rows do not offer recovery or purge',
  async ({ resource, label, name }) => {
    mockRoutes(200, {}, buildPositiveImpact(), {
      [resource]: { permissions: ['can_read', 'can_export'] },
    });
    renderArchivedList(storeWithReadAccess(label));

    const rowName = await screen.findByText(name);
    expect(
      screen.queryByRole('columnheader', { name: 'Actions' }),
    ).not.toBeInTheDocument();
    expect(screen.queryAllByTestId('archived-row-restore')).toHaveLength(0);
    expect(screen.queryAllByTestId('archived-row-purge')).toHaveLength(0);
    // findBy waits out antd's tooltip mouseEnterDelay, so the read-only copy
    // appearing is the timing anchor — only then is asserting the absence of
    // the editor copy meaningful (a query fired before the delay elapses
    // passes vacuously for either string).
    await userEvent.hover(rowName);
    expect(
      await screen.findByText(
        'Archived items must be recovered before they can be opened.',
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('Recover this item to open it'),
    ).not.toBeInTheDocument();
    expect(
      fetchMock.callHistory.calls(/\/(restore|purge|purge-impact)$/),
    ).toHaveLength(0);
  },
);

test.each([
  { label: 'Chart', name: 'Deleted Chart One' },
  { label: 'Dashboard', name: 'Deleted Dashboard One' },
  { label: 'Dataset', name: 'deleted_table_one' },
])(
  '$label write permission retains archived row actions',
  async ({ label, name }) => {
    mockRoutes();
    renderArchivedList(storeWithReadAccess(label));

    expect(
      (await screen.findAllByTestId('archived-row-restore'))[0],
    ).toBeEnabled();
    expect(screen.getAllByTestId('archived-row-purge')[0]).toBeEnabled();

    // Positive tooltip control: the editor DOES get the recover prompt —
    // proving the hover-and-wait mechanism can surface a tooltip at all,
    // which is what makes the read-only test's absence assertion credible.
    await userEvent.hover(screen.getByText(name));
    expect(
      await screen.findByText('Recover this item to open it'),
    ).toBeInTheDocument();
  },
);

test('delete permission alone does not authorize archived dashboard actions', async () => {
  mockRoutes(200, {}, buildPositiveImpact(), {
    dashboard: { permissions: ['can_read', 'can_delete'] },
  });
  renderArchivedList(storeWithReadAccess('Dashboard'));

  await screen.findByText('Deleted Dashboard One');
  expect(screen.queryAllByTestId('archived-row-restore')).toHaveLength(0);
  expect(screen.queryAllByTestId('archived-row-purge')).toHaveLength(0);
});

test('switching to a read-only type does not retain write actions', async () => {
  mockRoutes(200, {}, buildPositiveImpact(), {
    dashboard: { permissions: ['can_read'] },
  });
  renderArchivedList();
  await screen.findAllByTestId('archived-row-restore');

  await selectOption('Dashboard', 'Type');
  await screen.findByText('Deleted Dashboard One');
  expect(screen.queryAllByTestId('archived-row-restore')).toHaveLength(0);
  expect(screen.queryAllByTestId('archived-row-purge')).toHaveLength(0);

  await selectOption('Chart', 'Type');
  expect(
    (await screen.findAllByTestId('archived-row-restore'))[0],
  ).toBeEnabled();
});

test('archived actions remain hidden until write permissions load', async () => {
  let resolveInfo!: (response: { permissions: string[] }) => void;
  const infoResponse = new Promise<{ permissions: string[] }>(resolve => {
    resolveInfo = resolve;
  });
  mockRoutes(200, {}, buildPositiveImpact(), {
    dashboard: () => infoResponse,
  });
  renderArchivedList(storeWithReadAccess('Dashboard'));

  await screen.findByText('Deleted Dashboard One');
  expect(screen.queryAllByTestId('archived-row-restore')).toHaveLength(0);
  expect(screen.queryAllByTestId('archived-row-purge')).toHaveLength(0);

  resolveInfo({ permissions: ['can_read', 'can_write'] });
  expect(
    (await screen.findAllByTestId('archived-row-restore'))[0],
  ).toBeEnabled();
});

test('archived actions remain hidden when permissions cannot be loaded', async () => {
  mockRoutes(200, {}, buildPositiveImpact(), { dashboard: 500 });
  renderArchivedList(storeWithReadAccess('Dashboard'));

  await screen.findByText('Deleted Dashboard One');
  await waitFor(() => expect(mockAddDangerToast).toHaveBeenCalled());
  expect(screen.queryAllByTestId('archived-row-restore')).toHaveLength(0);
  expect(screen.queryAllByTestId('archived-row-purge')).toHaveLength(0);
});

test('restore posts to the per-type endpoint and refetches on success', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  const restoreButtons = await screen.findAllByTestId('archived-row-restore');
  fireEvent.click(restoreButtons[0]);

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(/chart\/uuid-1\/restore/);
    expect(calls).toHaveLength(1);
  });
  // refreshData() re-fetches the list (initial + post-restore refetch).
  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(/chart\/\?q/).length,
    ).toBeGreaterThanOrEqual(2);
  });
});

test('restore failure surfaces an error and leaves the row in place', async () => {
  mockRoutes(422);
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  const restoreButtons = await screen.findAllByTestId('archived-row-restore');
  fireEvent.click(restoreButtons[0]);

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(/chart\/uuid-1\/restore/)).toHaveLength(
      1,
    );
  });
  // No refetch on failure — the row stays.
  expect(fetchMock.callHistory.calls(/chart\/\?q/)).toHaveLength(1);
  expect(screen.getByText('Deleted Chart One')).toBeInTheDocument();
});

test('restoring an already-restored row (404) surfaces an error without crashing', async () => {
  // Simulates another actor having restored the object out from under this
  // view: the server answers 404 to the now-stale row's restore request.
  mockRoutes(404);
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  const restoreButtons = await screen.findAllByTestId('archived-row-restore');
  fireEvent.click(restoreButtons[0]);

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(/chart\/uuid-1\/restore/)).toHaveLength(
      1,
    );
  });
  await waitFor(() => {
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      expect.stringContaining('Failed to restore Deleted Chart One'),
    );
  });
  expect(mockAddDangerToast).toHaveBeenCalledTimes(1);
  // The page is still functional -- the list view did not crash.
  expect(screen.getByTestId('archived-list-view')).toBeInTheDocument();
});

test('row actions are keyboard-operable (Enter restores)', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  // ActionButton is a native <button>: Enter activation is browser
  // semantics, which userEvent implements (jsdom's fireEvent.keyDown
  // does not synthesize the click).
  const restoreButtons = await screen.findAllByTestId('archived-row-restore');
  expect(restoreButtons[0].tagName).toBe('BUTTON');
  // skipClick: no pointer click, so the only activation is the Enter
  // keypress itself; skipClick requires focusing manually first.
  restoreButtons[0].focus();
  await userEvent.type(restoreButtons[0], '{enter}', { skipClick: true });

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(/chart\/uuid-1\/restore/)).toHaveLength(
      1,
    );
  });
});

test('delete permanently requires typing DELETE, then posts to the purge endpoint and refetches', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  // Open the "delete forever" confirm for the first row...
  fireEvent.click((await screen.findAllByTestId('archived-row-purge'))[0]);
  // ...which keeps the platform's type-to-confirm gate: this is the most
  // destructive action on the page, so it must not carry less friction
  // than an ordinary delete elsewhere in the product.
  const confirmInput = await screen.findByTestId('delete-modal-input');
  // Nothing typed yet: confirming must not fire the request.
  fireEvent.click(await screen.findByText('Delete'));
  expect(fetchMock.callHistory.calls(/chart\/uuid-1\/purge/)).toHaveLength(0);

  fireEvent.change(confirmInput, { target: { value: 'DELETE' } });
  fireEvent.click(await screen.findByText('Delete'));

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(/chart\/uuid-1\/purge/)).toHaveLength(1);
  });
  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(/chart\/\?q/).length,
    ).toBeGreaterThanOrEqual(2);
  });
});

test('name search refetches with a contains filter on the name field', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  const searchInput = screen.getByPlaceholderText(/type a value/i);
  fireEvent.change(searchInput, { target: { value: 'invoice' } });
  fireEvent.keyDown(searchInput, { key: 'Enter', keyCode: 13 });

  await waitFor(() => {
    const hit = fetchMock.callHistory
      .calls(/chart\/\?q/)
      .find(call =>
        call.url.includes('(col:slice_name,opr:chart_all_text,value:invoice)'),
      );
    expect(hit).toBeTruthy();
  });
});

test('a search that matches nothing shows the empty-state and no restore actions', async () => {
  // The initial load returns real rows; only the search-triggered request
  // answers empty. If the list were empty from the start, this test could
  // pass even if the search never fired a request at all -- so the request
  // itself is asserted below before trusting the rendered empty state.
  fetchMock.get(infoEndpoint, { permissions: ['can_read', 'can_write'] });
  fetchMock.getOnce(listEndpoint, {
    result: mockCharts,
    count: mockCharts.length,
  });
  fetchMock.get(listEndpoint, { result: [], count: 0 });
  renderArchivedList();
  await screen.findByText('Deleted Chart One');

  const searchInput = screen.getByPlaceholderText(/type a value/i);
  fireEvent.change(searchInput, { target: { value: 'e2e_nonexistent' } });
  fireEvent.keyDown(searchInput, { key: 'Enter', keyCode: 13 });

  await waitFor(() => {
    const hit = fetchMock.callHistory
      .calls(/chart\/\?q/)
      .find(call =>
        call.url.includes(
          '(col:slice_name,opr:chart_all_text,value:e2e_nonexistent)',
        ),
      );
    expect(hit).toBeTruthy();
  });

  // ListView renders this hardcoded copy whenever a filter is active and the
  // result set is empty, overriding the page's own `emptyState` prop
  // entirely (see ListView.tsx) -- so this is the actual rendered text, not
  // the page's "No archived items" default.
  expect(
    await screen.findByText('No results match your filter criteria'),
  ).toBeInTheDocument();
  expect(screen.queryAllByTestId('archived-row-restore')).toHaveLength(0);
});

test('switching Type fetches the newly selected resource with its deleted-state filter', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  await selectOption('Dashboard', 'Type');

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(/dashboard\/\?q/);
    expect(calls.length).toBeGreaterThanOrEqual(1);
    expect(calls[calls.length - 1].url).toContain(
      'col:id,opr:dashboard_deleted_state,value:only',
    );
  });
});

test('a Name sort does not leak its per-type column into the next type', async () => {
  // The Name column sorts under a per-type id (slice_name / dashboard_title /
  // table_name), and ListView persists the active sort into the shared URL.
  // Flask-AppBuilder *rejects* an unknown order column rather than ignoring
  // it, so a chart sort carried across a Type switch would 400 the dashboard
  // list — and, being in the URL, stay broken across reloads. The type-change
  // handler clears the sort/pagination params so the new type starts from its
  // own defaults.
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  // Sort by Name on the chart list (the header, not the filter label)...
  fireEvent.click(screen.getByRole('columnheader', { name: 'Name' }));
  await waitFor(() => {
    expect(
      fetchMock.callHistory
        .calls(/chart\/\?q/)
        .some(call => call.url.includes('order_column:slice_name')),
    ).toBe(true);
  });

  // ...then switch to Dashboard.
  await selectOption('Dashboard', 'Type');

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(/dashboard\/\?q/);
    expect(calls.length).toBeGreaterThanOrEqual(1);
    // No call may replay the chart sort column against the dashboard API.
    calls.forEach(call => {
      expect(call.url).not.toContain('order_column:slice_name');
    });
  });
});

test('time-range preset sends a day count for the server to resolve', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  // The Time-range preset renders as a compact filter pill; selecting an
  // option applies immediately (no Apply button).
  fireEvent.click(screen.getByTestId('compact-filter-pill'));
  fireEvent.click(await screen.findByText('Last 30 days'));

  await waitFor(() => {
    const hit = fetchMock.callHistory
      .calls(/chart\/\?q/)
      // A day count, not an absolute cutoff: deleted_at is server-local, so
      // only the server's clock can window it correctly -- and a client
      // timestamp here was also frozen at mount and unstable in the URL.
      .find(call =>
        call.url.includes('col:deleted_at,opr:chart_deleted_recency,value:30'),
      );
    expect(hit).toBeTruthy();
  });
});

test('shows relative deletion time and the deleting user', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  // deleted_at is humanized to a relative "... ago" string.
  expect(screen.getAllByText(/ago$/i).length).toBeGreaterThan(0);
  // changed_by is rendered as the deleting user.
  expect(screen.getByText('Ada Lovelace')).toBeInTheDocument();
});

test('archived names do not link out, because the targets cannot show them', async () => {
  // Verified against a running instance: an archived dashboard's page 404s,
  // and an archived chart's explore page answers 200 with no chart and no
  // error — an empty new-chart screen rather than an explanation. A link that
  // silently goes nowhere is worse than no link.
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  expect(screen.getByText('Deleted Chart One').closest('a')).toBeNull();
});

test('dataset names are also plain text', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  await selectOption('Dataset', 'Type');

  const name = await screen.findByText('deleted_table_one');
  expect(name.closest('a')).toBeNull();
});

test('a second Recover click while the first is in flight is ignored', async () => {
  // Without a guard the retry lands after the row is already restored, so the
  // server answers 404 and the user is shown a failure toast after a success.
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  const [restore] = await screen.findAllByTestId('archived-row-restore');
  // userEvent v14's click() is itself async (it awaits internally between
  // pointerdown/pointerup and the resulting React commit), and each await
  // gives the microtask queue a chance to fully drain -- including the
  // mocked fetch resolving and the component's in-flight guard clearing in
  // its `finally`. That makes both an unawaited fire-and-forget sequence
  // and a fully-awaited sequential one race unpredictably or let each
  // click land as a legitimate, separate request rather than a genuine
  // "second click while the first is still in flight". fireEvent.click
  // stays synchronous in v14 (same pattern already used above for the
  // purge/delete flow), so it reliably fires all three clicks before any
  // of them yields back to the microtask queue -- exactly the scenario
  // the guard exists for.
  fireEvent.click(restore);
  fireEvent.click(restore);
  fireEvent.click(restore);

  await waitFor(() =>
    expect(fetchMock.callHistory.calls(restoreEndpoint).length).toBeGreaterThan(
      0,
    ),
  );
  expect(fetchMock.callHistory.calls(restoreEndpoint)).toHaveLength(1);
});

/**
 * The page fronts three independently-gated list APIs. Offering a type the
 * viewer cannot read sends them to a 403; the enforcement stays server-side,
 * this only keeps the selector honest.
 */

test('the type selector offers only the types the viewer can read', async () => {
  mockRoutes();
  renderArchivedList(storeWithReadAccess('Dashboard', 'Dataset'));
  await screen.findByTestId('archived-list-view');

  await userEvent.click(screen.getByRole('combobox', { name: /^Type(: |$)/ }));

  expect(
    await screen.findByRole('option', { name: 'Dashboard' }),
  ).toBeInTheDocument();
  expect(screen.getByRole('option', { name: 'Dataset' })).toBeInTheDocument();
  expect(
    screen.queryByRole('option', { name: 'Chart' }),
  ).not.toBeInTheDocument();
});

test('the initial type is one the viewer can read, not a fixed default', async () => {
  // A dataset-only viewer must not land on an empty Chart tab.
  mockRoutes();
  renderArchivedList(storeWithReadAccess('Dataset'));
  await screen.findByTestId('archived-list-view');

  expect(await screen.findByText('deleted_table_one')).toBeInTheDocument();
});

test('a name search survives switching Type instead of breaking the list', async () => {
  // The Name filter queries a different column per type (slice_name /
  // dashboard_title / table_name), but ListView persists applied filters in
  // one shared ?filters= param. Keyed by the API column, the entry left
  // behind by the previous type could not be claimed by the new type's
  // filter list, so it reached fetchData with no operator and rison refused
  // to encode it -- the list then never loaded at all.
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  fireEvent.change(screen.getByPlaceholderText(/type a value/i), {
    target: { value: 'quarterly' },
  });
  fireEvent.keyDown(screen.getByPlaceholderText(/type a value/i), {
    key: 'Enter',
    keyCode: 13,
  });
  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(/chart\/\?q/).length,
    ).toBeGreaterThanOrEqual(1);
  });

  await selectOption('Dashboard', 'Type');

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(/dashboard\/\?q/);
    expect(calls.length).toBeGreaterThanOrEqual(1);
    // The search carries over onto the dashboard's own name column, and the
    // request is well-formed rather than never issued.
    const last = calls[calls.length - 1].url;
    expect(last).toContain('dashboard_title');
    expect(last).not.toContain('slice_name');
  });
});

test('a blocked permanent delete tells the user what is blocking it', async () => {
  // The backend answers 422 carrying the reason (an alert or report still
  // referencing the chart), and the docs promise that reason is shown. It is
  // the only thing telling the user what to remove before retrying, so a
  // generic "Failed to delete" leaves them stuck.
  mockRoutes(200, {
    status: 422,
    body: { message: 'Chart is referenced by alert "Daily revenue"' },
  });
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  fireEvent.click((await screen.findAllByTestId('archived-row-purge'))[0]);
  fireEvent.change(await screen.findByTestId('delete-modal-input'), {
    target: { value: 'DELETE' },
  });
  fireEvent.click(await screen.findByText('Delete'));

  await waitFor(() => {
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      expect.stringContaining('Daily revenue'),
    );
  });
});

test('a viewer who can read none of the types gets an empty state, not three 403s', async () => {
  // Offering types the roles cannot read would make the page immediately
  // fetch an API that answers 403 and read as broken. A permissions fact
  // deserves a sentence, and the shell's server-side admission refuses such
  // viewers anyway -- the client should agree with it, not contradict it.
  mockRoutes();
  renderArchivedList(storeWithReadAccess());

  expect(
    await screen.findByTestId('archived-no-readable-types'),
  ).toBeInTheDocument();
  // No list fetch was ever issued.
  expect(fetchMock.callHistory.calls(/chart\/\?q/)).toHaveLength(0);
});

test('labels the dataset type "Datasource" when semantic layers is enabled', async () => {
  (isFeatureEnabled as jest.Mock).mockImplementation(
    (flag: FeatureFlag) => flag === FeatureFlag.SemanticLayers,
  );
  mockRoutes();
  renderArchivedList();
  await screen.findByText('Deleted Chart One');

  await userEvent.click(screen.getByRole('combobox', { name: /^Type(: |$)/ }));
  expect(
    await screen.findByRole('option', { name: 'Datasource' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('option', { name: 'Dataset' }),
  ).not.toBeInTheDocument();

  // Selecting the renamed option still drives the dataset resource —
  // the underlying type value is flag-independent.
  await selectOption('Datasource', 'Type');
  await screen.findByText('deleted_table_one');
  expect(
    fetchMock.callHistory.calls(datasetListEndpoint).length,
  ).toBeGreaterThan(0);
  // Pin the Type COLUMN cell, not just the Select's own rendered value.
  const datasetRow = screen.getByText('deleted_table_one').closest('tr');
  expect(
    within(datasetRow as HTMLElement).getByText('Datasource'),
  ).toBeInTheDocument();
});

test('labels the dataset type "Dataset" when semantic layers is disabled', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByText('Deleted Chart One');

  await userEvent.click(screen.getByRole('combobox', { name: /^Type(: |$)/ }));
  expect(
    await screen.findByRole('option', { name: 'Dataset' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('option', { name: 'Datasource' }),
  ).not.toBeInTheDocument();

  await selectOption('Dataset', 'Type');
  await screen.findByText('deleted_table_one');
  expect(
    fetchMock.callHistory.calls(datasetListEndpoint).length,
  ).toBeGreaterThan(0);
  const datasetRow = screen.getByText('deleted_table_one').closest('tr');
  expect(
    within(datasetRow as HTMLElement).getByText('Dataset'),
  ).toBeInTheDocument();
});

test('lists and restores semantic views when semantic layers is enabled', async () => {
  (isFeatureEnabled as jest.Mock).mockImplementation(
    (flag: FeatureFlag) => flag === FeatureFlag.SemanticLayers,
  );
  mockRoutes();
  fetchMock.get('glob:*/api/v1/semantic_view/_info*', {
    permissions: ['can_read', 'can_write'],
  });
  fetchMock.get('glob:*/api/v1/semantic_view/?*', {
    result: [
      {
        id: 7,
        uuid: '00000000-0000-0000-0000-000000000007',
        name: 'archived_orders_view',
        deleted_at: '2026-11-01T00:00:00',
        deleted_at_delta_humanized: 'a month ago',
      },
    ],
    count: 1,
  });
  const restore: string = 'glob:*/api/v1/semantic_view/*/restore';
  fetchMock.post(restore, {});
  renderArchivedList();
  await screen.findByText('Deleted Chart One');

  await selectOption('Semantic view', 'Type');
  await screen.findByText('archived_orders_view');
  const listCall = fetchMock.callHistory
    .calls('glob:*/api/v1/semantic_view/?*')
    .at(-1);
  expect(listCall?.url).toContain('semantic_view_deleted_state');

  await userEvent.click(
    (await screen.findAllByTestId('archived-row-restore'))[0],
  );
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(restore)).toHaveLength(1),
  );
  expect(fetchMock.callHistory.calls(restore)[0].url).toContain(
    '/api/v1/semantic_view/00000000-0000-0000-0000-000000000007/restore',
  );
});

test('does not offer semantic views when semantic layers is disabled', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByText('Deleted Chart One');

  await userEvent.click(screen.getByRole('combobox', { name: /^Type(: |$)/ }));
  await screen.findByRole('option', { name: 'Dataset' });
  expect(
    screen.queryByRole('option', { name: 'Semantic view' }),
  ).not.toBeInTheDocument();
});

const openDatasetPurgeModal = async () => {
  await selectOption('Dataset', 'Type');
  await screen.findByText('deleted_table_one');
  fireEvent.click((await screen.findAllByTestId('archived-row-purge'))[0]);
};

test('dataset purge shows positive, archived, and restricted impact', async () => {
  mockRoutes();
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  await openDatasetPurgeModal();

  expect(await screen.findByText('2 Charts')).toBeInTheDocument();
  expect(screen.getByText('Revenue chart')).toBeInTheDocument();
  expect(
    within(screen.getByRole('dialog')).getByLabelText('Archived'),
  ).toBeInTheDocument();
  expect(screen.getByText('1 additional restricted Chart')).toBeInTheDocument();
  expect(screen.getByText('Executive dashboard').closest('a')).not.toBeNull();
});

test('dataset purge renders an explicit zero only after impact loads', async () => {
  mockRoutes(200, {}, buildImpact());
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  await openDatasetPurgeModal();

  expect(await screen.findByText('No affected charts.')).toBeInTheDocument();
  expect(screen.getByText('No affected dashboards.')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled();
  await userEvent.type(screen.getByTestId('delete-modal-input'), 'DELETE');
  expect(screen.getByRole('button', { name: 'Delete' })).toBeEnabled();
});

test('dataset purge fails closed when impact is unavailable', async () => {
  mockRoutes(200, {}, 500);
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  await openDatasetPurgeModal();

  expect(
    await screen.findByText(/deletion impact could not be determined/i),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled();
  expect(screen.queryByText('No affected charts.')).not.toBeInTheDocument();
  expect(fetchMock.callHistory.calls(datasetPurgeEndpoint)).toHaveLength(0);
});

test('a purge that succeeds after the modal closes still toasts and refetches', async () => {
  let resolvePurge: (value: {
    status: number;
    body: object;
  }) => void = () => {};
  const deferredPurge = new Promise<{ status: number; body: object }>(
    resolve => {
      resolvePurge = resolve;
    },
  );
  mockRoutes(200, deferredPurge);
  renderArchivedList();
  await screen.findByTestId('archived-list-view');
  await openDatasetPurgeModal();
  await screen.findByText('2 Charts');

  await userEvent.type(screen.getByTestId('delete-modal-input'), 'DELETE');
  await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
  const listCallsBefore =
    fetchMock.callHistory.calls(datasetListEndpoint).length;

  // The user closes the modal while the purge request is still in flight;
  // the deletion still happens server-side.
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

  resolvePurge({ status: 200, body: { message: 'OK' } });

  await waitFor(() =>
    expect(mockAddSuccessToast).toHaveBeenCalledWith(
      expect.stringContaining('deleted successfully'),
    ),
  );
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(datasetListEndpoint).length,
    ).toBeGreaterThan(listCallsBefore),
  );
});

test('impact entries with non-application URLs render as text, not links', async () => {
  mockRoutes(
    200,
    {},
    buildImpact({
      dashboards: {
        count: 2,
        restricted_count: 0,
        result: [
          {
            uuid: 'external-dashboard',
            name: 'External dashboard',
            archived: false,
            url: 'https://evil.example/dashboard',
          },
          {
            uuid: 'schemeless-dashboard',
            name: 'Schemeless dashboard',
            archived: false,
            url: '//evil.example/dashboard',
          },
        ],
      },
    }),
  );
  renderArchivedList();
  await screen.findByTestId('archived-list-view');

  await openDatasetPurgeModal();

  expect(await screen.findByText('External dashboard')).toBeInTheDocument();
  expect(screen.getByText('External dashboard').closest('a')).toBeNull();
  expect(screen.getByText('Schemeless dashboard').closest('a')).toBeNull();
});

test('a 409 replaces impact and re-arms DELETE confirmation', async () => {
  const changedImpact = buildImpact({
    impact_token: 'v1:changed-impact',
    charts: { count: 1, restricted_count: 0, result: [] },
  });
  mockRoutes(200, {
    status: 409,
    body: {
      message: 'Impact changed',
      reason: 'purge_impact_changed',
      impact: changedImpact,
    },
  });
  renderArchivedList();
  await screen.findByTestId('archived-list-view');
  await openDatasetPurgeModal();
  await screen.findByText('2 Charts');

  await userEvent.type(screen.getByTestId('delete-modal-input'), 'DELETE');
  await userEvent.click(screen.getByRole('button', { name: 'Delete' }));

  expect(await screen.findByRole('alert')).toHaveTextContent(
    /affected charts or dashboards changed/i,
  );
  expect(screen.getByText('1 Chart')).toBeInTheDocument();
  expect(screen.getByTestId('delete-modal-input')).toHaveValue('');
  expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled();
});

test.each([
  ['dashboard', 'Deleted Dashboard One'],
  ['dataset', 'deleted_table_one'],
  ['chart', 'Deleted Chart One'],
  ['unknown', 'Deleted Chart One'],
])(
  'archive deep link type %s selects the permitted collection',
  async (type, name) => {
    mockRoutes();
    renderArchivedList(store, `/archived/?type=${type}`);
    expect(await screen.findByText(name)).toBeInTheDocument();
  },
);

test('archive deep link cannot select a type the user cannot read', async () => {
  mockRoutes();
  renderArchivedList(storeWithReadAccess('Dashboard'), '/archived/?type=chart');
  expect(await screen.findByText('Deleted Dashboard One')).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(listEndpoint)).toHaveLength(0);
});

test.each([
  ['dashboard', 'Deleted Dashboard One'],
  ['dataset', 'deleted_table_one'],
] as const)(
  'menu navigation remembers a successful %s archive',
  async (type, name) => {
    mockRoutes();
    (isFeatureEnabled as jest.Mock).mockReturnValue(true);
    rememberArchivedType(type);
    renderArchivedList();
    expect(await screen.findByText(name)).toBeInTheDocument();
  },
);

test.each(['foo', 'DASHBOARD'])(
  'normalizes invalid type %s to the default',
  async value => {
    mockRoutes();
    renderArchivedList(store, `/archived/?type=${value}`);
    expect(await screen.findByText('Deleted Chart One')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId('archive-location')).toHaveTextContent(
        'type=chart',
      ),
    );
  },
);

test('a remembered archive type cannot bypass collection permissions', async () => {
  mockRoutes();
  (isFeatureEnabled as jest.Mock).mockReturnValue(true);
  rememberArchivedType('dataset');
  renderArchivedList(storeWithReadAccess('Dashboard'));
  expect(await screen.findByText('Deleted Dashboard One')).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(datasetListEndpoint)).toHaveLength(0);
});

test('explicit archive links override the remembered collection', async () => {
  mockRoutes();
  (isFeatureEnabled as jest.Mock).mockReturnValue(true);
  rememberArchivedType('dataset');
  renderArchivedList(store, '/archived/?type=dashboard');
  expect(await screen.findByText('Deleted Dashboard One')).toBeInTheDocument();
});

test('Back and Forward restore the selected archived type', async () => {
  mockRoutes();
  renderArchivedList(store, '/archived/?type=chart');
  await screen.findByTestId('archived-list-view');
  await selectOption('Dashboard', 'Type');
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(/dashboard\/\?q/).length,
    ).toBeGreaterThan(0),
  );
  fireEvent.click(screen.getByText('History Back'));
  await screen.findByText('Deleted Chart One');
  fireEvent.click(screen.getByText('History Forward'));
  expect(await screen.findByText('Deleted Dashboard One')).toBeInTheDocument();
  expect(screen.queryByText('Deleted Chart One')).not.toBeInTheDocument();
});

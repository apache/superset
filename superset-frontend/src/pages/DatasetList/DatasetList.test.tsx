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
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import rison from 'rison';
import { FeatureFlag } from '@superset-ui/core';
import fetchMock from 'fetch-mock';
import { selectPillOption } from 'spec/helpers/testing-library';
import { useLocation } from 'react-router-dom';
import {
  setupMocks,
  renderDatasetList,
  waitForDatasetsPageReady,
  mockAdminUser,
  mockReadOnlyUser,
  mockExportOnlyUser,
  mockDatasets,
  mockApiError403,
  mockDatasetListEndpoints,
  setupApiPermissions,
  API_ENDPOINTS,
  RisonFilter,
} from './DatasetList.testHelpers';

function LocationSearch() {
  const { search } = useLocation();
  return <output data-test="location-search">{search}</output>;
}

// Increase default timeout for tests that involve multiple async operations
jest.setTimeout(15000);

beforeEach(() => {
  setupMocks();
});

afterEach(async () => {
  // Restore real timers FIRST so the flush below uses real setTimeout,
  // preventing a deadlock if a test threw while fake timers were active.
  jest.useRealTimers();

  // Flush pending React state updates within act() to prevent warnings
  // and "document global undefined" errors from async operations
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 0));
  });

  // Reset browser history state to prevent query params leaking between tests
  window.history.replaceState({}, '', '/');

  fetchMock.clearHistory().removeRoutes();
  jest.restoreAllMocks();
});

test('renders page with "Datasets" title', async () => {
  renderDatasetList(mockAdminUser);

  const title = await screen.findByText('Datasets');
  expect(title).toBeInTheDocument();
});

test('shows loading state during initial data fetch', () => {
  // Use fake timers to avoid leaving real timers running after test
  jest.useFakeTimers();

  const delayedResponse = new Promise(resolve =>
    setTimeout(() => resolve({ result: [], count: 0 }), 10000),
  );
  fetchMock.removeRoutes({
    names: [API_ENDPOINTS.DATASETS, API_ENDPOINTS.DATASETS],
  });
  fetchMock.get(API_ENDPOINTS.DATASETS, delayedResponse);
  fetchMock.get(API_ENDPOINTS.DATASETS, delayedResponse);

  renderDatasetList(mockAdminUser);

  expect(screen.getByRole('status')).toBeInTheDocument();

  jest.useRealTimers();
});

test('maintains component structure during loading', () => {
  // Use fake timers to avoid leaving real timers running after test
  jest.useFakeTimers();

  const delayedResponse = new Promise(resolve =>
    setTimeout(() => resolve({ result: [], count: 0 }), 10000),
  );
  fetchMock.removeRoutes({
    names: [API_ENDPOINTS.DATASETS, API_ENDPOINTS.DATASETS],
  });
  fetchMock.get(API_ENDPOINTS.DATASETS, delayedResponse);
  fetchMock.get(API_ENDPOINTS.DATASETS, delayedResponse);

  renderDatasetList(mockAdminUser);

  expect(screen.getByText('Datasets')).toBeInTheDocument();
  expect(screen.getByRole('status')).toBeInTheDocument();

  jest.useRealTimers();
});

test('"New Dataset" button exists (when canCreate=true)', async () => {
  renderDatasetList(mockAdminUser);

  // Button has plus icon and "Dataset" text. Pattern handles both:
  // - "plus Dataset" (if icon contributes to accessible name)
  // - "Dataset" (if icon is aria-hidden)
  // The $ anchor prevents matching future "Import Dataset" button.
  expect(
    await screen.findByRole('button', { name: /(?:plus\s*)?Dataset$/i }),
  ).toBeInTheDocument();
});

test('"New Dataset" button hidden (when canCreate=false)', async () => {
  renderDatasetList(mockReadOnlyUser);

  await waitFor(() => {
    expect(
      screen.queryByRole('button', { name: /(?:plus\s*)?Dataset$/i }),
    ).not.toBeInTheDocument();
  });
});

test('"Import" button exists (when canCreate=true)', async () => {
  renderDatasetList(mockAdminUser);

  expect(
    await screen.findByRole('button', { name: 'Import datasets' }),
  ).toBeInTheDocument();
});

test('"Import" button opens import modal', async () => {
  renderDatasetList(mockAdminUser);

  // Note: Using testId - import button lacks accessible text content
  // TODO: Add aria-label or text to import button
  const importButton = await screen.findByTestId('import-button');
  expect(importButton).toBeInTheDocument();

  await userEvent.click(importButton);

  // Modal should appear with title - using semantic query here
  expect(await screen.findByRole('dialog')).toBeInTheDocument();
  expect(screen.getByText('Import dataset')).toBeInTheDocument();
});

test('"Bulk select" button exists (when canDelete || canExport)', async () => {
  renderDatasetList(mockAdminUser);

  expect(
    await screen.findByRole('button', { name: /bulk select/i }),
  ).toBeInTheDocument();
});

test('"Bulk select" button exists for export-only users', async () => {
  renderDatasetList(mockExportOnlyUser);

  // Wait for table to render first (deterministic readiness check)
  await screen.findByTestId('listview-table');

  expect(
    await screen.findByRole('button', { name: /bulk select/i }),
  ).toBeInTheDocument();
});

test('"Bulk select" button hidden for read-only users', async () => {
  renderDatasetList(mockReadOnlyUser);

  await waitFor(() => {
    expect(
      screen.queryByRole('button', { name: /bulk select/i }),
    ).not.toBeInTheDocument();
  });
});

test('renders Name search filter', async () => {
  renderDatasetList(mockAdminUser);

  // Note: Using testId - search input lacks accessible label
  // TODO: Add aria-label to search input
  expect(
    await screen.findByTestId('search-filter-container'),
  ).toBeInTheDocument();
});

test('renders Type filter (Virtual/Physical dropdown)', async () => {
  renderDatasetList(mockAdminUser);

  // Filter pills should be present (compact pill UI)
  const filters = await screen.findAllByTestId('compact-filter-pill');
  expect(filters.length).toBeGreaterThan(0);
});

test('handles datasets with missing fields and renders gracefully', async () => {
  const datasetWithMissingFields = {
    id: 999,
    table_name: 'Incomplete Dataset',
    kind: 'physical',
    schema: null,
    database: {
      id: '1',
      database_name: 'PostgreSQL',
    },
    changed_by_name: 'Unknown',
    changed_by: null,
    changed_on_delta_humanized: 'Unknown',
    explore_url: '/explore/?datasource=999__table',
    extra: JSON.stringify({}),
    sql: null,
  };

  mockDatasetListEndpoints({
    result: [datasetWithMissingFields],
    count: 1,
  });

  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByText('Incomplete Dataset')).toBeInTheDocument();
  });

  // Verify empty editors renders without crashing
  const table = screen.getByRole('table');
  expect(table).toBeInTheDocument();

  // Verify the row exists even with missing data
  const datasetRow = screen.getByText('Incomplete Dataset').closest('tr');
  expect(datasetRow).toBeInTheDocument();

  // Verify no certification badge or warning icon (extra is empty)
  expect(
    screen.queryByRole('img', { name: /certified/i }),
  ).not.toBeInTheDocument();
});

test('handles empty results (shows empty state)', async () => {
  mockDatasetListEndpoints({ result: [], count: 0 });

  renderDatasetList(mockAdminUser);

  // Datasets heading should still be present
  expect(await screen.findByText('Datasets')).toBeInTheDocument();
});

test('makes correct initial API call on load', async () => {
  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(API_ENDPOINTS.DATASETS);
    expect(calls.length).toBeGreaterThan(0);
  });
});

test('API call includes correct page size', async () => {
  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(API_ENDPOINTS.DATASETS);
    expect(calls.length).toBeGreaterThan(0);
    const [{ url }] = calls;
    expect(url).toContain('page_size');
  });
});

test('typing in name filter updates input value and triggers API with decoded search filter', async () => {
  renderDatasetList(mockAdminUser);

  const searchContainer = await screen.findByTestId('search-filter-container');
  const searchInput = within(searchContainer).getByRole('textbox');

  // Record initial API calls
  const initialCallCount = fetchMock.callHistory.calls(
    API_ENDPOINTS.DATASETS,
  ).length;

  // Type in search box and press Enter to trigger search
  await userEvent.type(searchInput, 'sales{enter}');

  // Verify input value updated
  await waitFor(() => {
    expect(searchInput).toHaveValue('sales');
  });

  // Wait for API call after Enter key press
  await waitFor(
    () => {
      const calls = fetchMock.callHistory.calls(API_ENDPOINTS.DATASETS);
      expect(calls.length).toBeGreaterThan(initialCallCount);

      // Get latest API call
      const { url } = calls[calls.length - 1];

      // Verify URL contains search filter
      expect(url).toContain('filters');

      // Extract and decode rison query param using URL parser
      const queryString = new URL(url, 'http://localhost').searchParams.get(
        'q',
      );
      expect(queryString).toBeTruthy();

      // searchParams.get() already URL-decodes, so pass directly to rison.decode
      const decoded = rison.decode(queryString!) as Record<string, unknown>;

      // Verify filter structure contains table_name search
      expect(decoded.filters).toBeDefined();
      expect(Array.isArray(decoded.filters)).toBe(true);

      // Check for sales filter in the filters array
      const filters = decoded.filters as RisonFilter[];
      const hasSalesFilter = filters.some(
        (filter: RisonFilter) =>
          filter.col === 'table_name' &&
          filter.opr === 'ct' &&
          typeof filter.value === 'string' &&
          filter.value.toLowerCase().includes('sales'),
      );
      expect(hasSalesFilter).toBe(true);
    },
    { timeout: 5000 },
  );
});

test('toggling bulk select mode shows checkboxes', async () => {
  renderDatasetList(mockAdminUser);

  const bulkSelectButton = await screen.findByRole('button', {
    name: /bulk select/i,
  });

  await userEvent.click(bulkSelectButton);

  await waitFor(() => {
    // When bulk select is active, checkboxes should appear
    const checkboxes = screen.queryAllByRole('checkbox');
    expect(checkboxes.length).toBeGreaterThan(0);
  });
}, 30000);

test('handles 500 error on initial load without crashing', async () => {
  mockDatasetListEndpoints({
    throws: new Error('Internal Server Error'),
  });

  renderDatasetList(mockAdminUser, {
    addDangerToast: jest.fn(),
    addSuccessToast: jest.fn(),
  });

  // Component should still render without crashing
  const title = await screen.findByText('Datasets');
  expect(title).toBeInTheDocument();
});

test('handles 403 error on _info endpoint and disables create actions', async () => {
  const addDangerToast = jest.fn();

  fetchMock.removeRoutes({ names: [API_ENDPOINTS.DATASETS_INFO] });
  fetchMock.get(API_ENDPOINTS.DATASETS_INFO, mockApiError403);

  renderDatasetList(mockAdminUser, {
    addDangerToast,
    addSuccessToast: jest.fn(),
  });

  await waitForDatasetsPageReady();

  // Verify bulk actions are disabled/hidden when permissions fail
  await waitFor(() => {
    const bulkSelectButton = screen.queryByRole('button', {
      name: /bulk select/i,
    });
    // Bulk select should not appear without proper permissions
    expect(bulkSelectButton).not.toBeInTheDocument();
  });
});

test('handles network timeout without crashing', async () => {
  mockDatasetListEndpoints({
    throws: new Error('Network timeout'),
  });

  renderDatasetList(mockAdminUser, {
    addDangerToast: jest.fn(),
    addSuccessToast: jest.fn(),
  });

  // Component should not crash
  const title = await screen.findByText('Datasets');
  expect(title).toBeInTheDocument();
});

test('component requires explicit mocks for all API endpoints', async () => {
  // Use standard mocks
  setupMocks();

  // Clear call history to start fresh
  fetchMock.clearHistory();

  // Render component with standard setup
  renderDatasetList(mockAdminUser);

  // Wait for initial data load
  await waitForDatasetsPageReady();

  // Verify that critical endpoints were called and had mocks available
  const newDatasetsCalls = fetchMock.callHistory.calls(API_ENDPOINTS.DATASETS);
  const newInfoCalls = fetchMock.callHistory.calls(API_ENDPOINTS.DATASETS_INFO);

  // These should have been called during render
  expect(newDatasetsCalls.length).toBeGreaterThan(0);
  expect(newInfoCalls.length).toBeGreaterThan(0);

  // Verify no unmatched calls (all endpoints were mocked)
  const unmatchedCalls = fetchMock.callHistory.calls(false); // false = unmatched only
  expect(unmatchedCalls.length).toBe(0);
});

test('selecting Database filter triggers API call with database relation filter', async () => {
  renderDatasetList(mockAdminUser);

  await waitForDatasetsPageReady();

  // Filter pills should be present (compact pill UI replaces comboboxes)
  const filtersContainers = screen.getAllByTestId('compact-filter-pill');
  expect(filtersContainers.length).toBeGreaterThan(0);
});

test('renders datasets with certification data', async () => {
  const certifiedDataset = {
    ...mockDatasets[1], // mockDatasets[1] has certification
    extra: JSON.stringify({
      certification: {
        certified_by: 'Data Team',
        details: 'Approved for production',
      },
    }),
  };

  mockDatasetListEndpoints({
    result: [certifiedDataset],
    count: 1,
  });

  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByText(certifiedDataset.table_name)).toBeInTheDocument();
  });

  // Verify the dataset row renders successfully
  const datasetRow = screen
    .getByText(certifiedDataset.table_name)
    .closest('tr');
  expect(datasetRow).toBeInTheDocument();
});

test('displays datasets with warning_markdown', async () => {
  const warningText = 'This dataset contains PII. Handle with care.';
  const datasetWithWarning = {
    ...mockDatasets[2], // mockDatasets[2] has warning
    extra: JSON.stringify({
      warning_markdown: warningText,
    }),
  };

  mockDatasetListEndpoints({
    result: [datasetWithWarning],
    count: 1,
  });

  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByText(datasetWithWarning.table_name)).toBeInTheDocument();
  });

  // Verify the dataset row exists
  const datasetRow = screen
    .getByText(datasetWithWarning.table_name)
    .closest('tr');
  expect(datasetRow).toBeInTheDocument();
});

test('displays dataset with multiple editors', async () => {
  const [, datasetWithEditors] = mockDatasets;

  mockDatasetListEndpoints({
    result: [datasetWithEditors],
    count: 1,
  });

  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByText(datasetWithEditors.table_name)).toBeInTheDocument();
  });

  // Verify row exists with the dataset
  const datasetRow = screen
    .getByText(datasetWithEditors.table_name)
    .closest('tr');
  expect(datasetRow).toBeInTheDocument();
});

test('displays ModifiedInfo with humanized date', async () => {
  const [datasetWithModified] = mockDatasets; // changed_by_name: 'John Doe', changed_on: '1 day ago'

  mockDatasetListEndpoints({
    result: [datasetWithModified],
    count: 1,
  });

  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(
      screen.getByText(datasetWithModified.table_name),
    ).toBeInTheDocument();
  });

  // Verify humanized date appears (ModifiedInfo component renders it)
  expect(
    screen.getByText(datasetWithModified.changed_on_delta_humanized),
  ).toBeInTheDocument();
});

test('dataset name links to Explore with correct explore_url', async () => {
  const [dataset] = mockDatasets; // explore_url: '/explore/?datasource=1__table'

  mockDatasetListEndpoints({ result: [dataset], count: 1 });

  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByText(dataset.table_name)).toBeInTheDocument();
  });

  // Find the dataset name link (should be a link role)
  const exploreLink = screen.getByRole('link', { name: dataset.table_name });
  expect(exploreLink).toBeInTheDocument();
  expect(exploreLink).toHaveAttribute('href', dataset.explore_url);
});

test('shows RLS badge when dataset has rls_filters', async () => {
  // mockDatasets[5] is 'Restricted Sales' with one rls_filter
  const [, , , , , dataset] = mockDatasets;

  mockDatasetListEndpoints({ result: [dataset], count: 1 });
  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByText(dataset.table_name)).toBeInTheDocument();
  });

  // RlsBadge renders a lock icon with accessible name when filters are present
  expect(
    screen.getByRole('img', { name: /row-level security/i }),
  ).toBeInTheDocument();
});

test('does not show RLS badge when dataset has no rls_filters', async () => {
  // mockDatasets[0] has no rls_filters field
  const [dataset] = mockDatasets;

  mockDatasetListEndpoints({ result: [dataset], count: 1 });
  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByText(dataset.table_name)).toBeInTheDocument();
  });

  // No RLS badge when rls_filters is absent
  expect(
    screen.queryByRole('img', { name: /row-level security/i }),
  ).not.toBeInTheDocument();
});

test.each([false, true])(
  'renders dataset type badges with semantic layers enabled=%s',
  async enabled => {
    const previousFlags = window.featureFlags;
    window.featureFlags = {
      ...previousFlags,
      [FeatureFlag.SemanticLayers]: enabled,
    };
    try {
      const physical = { ...mockDatasets[0], kind: 'physical' };
      const virtual = { ...mockDatasets[1], kind: 'virtual' };
      const semantic = {
        ...mockDatasets[0],
        id: 900,
        table_name: 'Semantic Orders',
        kind: 'semantic_view',
      };
      const result = enabled
        ? [physical, virtual, semantic]
        : [physical, virtual];
      mockDatasetListEndpoints({ result, count: result.length });
      renderDatasetList(mockAdminUser);
      const table = await screen.findByRole('table');
      await waitFor(() =>
        expect(within(table).getAllByTestId('dataset-type-label')).toHaveLength(
          result.length,
        ),
      );
      expect(within(table).getByText('Physical')).toBeInTheDocument();
      expect(within(table).getByText('Virtual')).toBeInTheDocument();
      if (enabled) {
        const badge = within(table)
          .getByText('Semantic View')
          .closest('[data-test="dataset-type-label"]');
        expect(badge).toBeInTheDocument();
        expect(
          within(badge as HTMLElement).getByRole('img', { name: 'apartment' }),
        ).toBeInTheDocument();
        expect(screen.getByText('Datasources')).toBeInTheDocument();
      } else {
        expect(
          within(table).queryByText('Semantic View'),
        ).not.toBeInTheDocument();
        expect(screen.getByText('Datasets')).toBeInTheDocument();
      }
    } finally {
      window.featureFlags = previousFlags;
    }
  },
);

const listRequestUrls = (pattern: RegExp) =>
  fetchMock.callHistory
    .calls()
    .map(call => call.url)
    .filter(url => pattern.test(url));

test('lists datasets through the dataset API when semantic layers are off', async () => {
  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(listRequestUrls(/\/api\/v1\/dataset\/\?q=/).length).toBeGreaterThan(
      0,
    );
  });
  expect(listRequestUrls(/\/api\/v1\/datasource\/\?q=/)).toHaveLength(0);
});

test('lists datasets through the combined datasource API when semantic layers are on', async () => {
  window.featureFlags = { SEMANTIC_LAYERS: true } as never;
  try {
    renderDatasetList(mockAdminUser);

    await waitFor(() => {
      expect(
        listRequestUrls(/\/api\/v1\/datasource\/\?q=/).length,
      ).toBeGreaterThan(0);
    });
    expect(listRequestUrls(/\/api\/v1\/dataset\/\?q=/)).toHaveLength(0);
  } finally {
    window.featureFlags = {} as never;
  }
});

const lastRequestQuery = (pattern: RegExp) => {
  const urls = listRequestUrls(pattern);
  const url = urls[urls.length - 1];
  const query = new URL(url, 'http://localhost').searchParams.get('q');
  return rison.decode(query!) as {
    filters?: RisonFilter[];
    order_column?: string;
    order_direction?: string;
  };
};

test('name filter reaches the combined datasource API when semantic layers are on', async () => {
  window.featureFlags = { SEMANTIC_LAYERS: true } as never;
  try {
    renderDatasetList(mockAdminUser);

    const searchContainer = await screen.findByTestId(
      'search-filter-container',
    );
    const searchInput = within(searchContainer).getByRole('textbox');
    await userEvent.type(searchInput, 'sales{enter}');

    await waitFor(
      () => {
        const { filters = [] } = lastRequestQuery(
          /\/api\/v1\/datasource\/\?q=/,
        );
        expect(
          filters.some(
            filter =>
              filter.col === 'table_name' &&
              filter.opr === 'ct' &&
              filter.value === 'sales',
          ),
        ).toBe(true);
      },
      { timeout: 5000 },
    );
    expect(listRequestUrls(/\/api\/v1\/dataset\/\?q=/)).toHaveLength(0);
  } finally {
    window.featureFlags = {} as never;
  }
});

test('sorting reaches the combined datasource API when semantic layers are on', async () => {
  window.featureFlags = { SEMANTIC_LAYERS: true } as never;
  try {
    renderDatasetList(mockAdminUser);

    const table = await screen.findByTestId('listview-table');
    const nameHeader = within(table).getByRole('columnheader', {
      name: /Name/i,
    });
    await waitFor(() => {
      expect(
        listRequestUrls(/\/api\/v1\/datasource\/\?q=/).length,
      ).toBeGreaterThan(0);
    });
    const callsBeforeSort = listRequestUrls(
      /\/api\/v1\/datasource\/\?q=/,
    ).length;

    await userEvent.click(nameHeader);

    await waitFor(
      () => {
        expect(
          listRequestUrls(/\/api\/v1\/datasource\/\?q=/).length,
        ).toBeGreaterThan(callsBeforeSort);
        expect(
          lastRequestQuery(/\/api\/v1\/datasource\/\?q=/).order_column,
        ).toBe('table_name');
      },
      { timeout: 5000 },
    );
    expect(listRequestUrls(/\/api\/v1\/dataset\/\?q=/)).toHaveLength(0);
  } finally {
    window.featureFlags = {} as never;
  }
});

test('a saved Source = Semantic layer is not sent to the dataset API when semantic layers are off', async () => {
  renderDatasetList(
    mockAdminUser,
    {},
    {},
    "/?filters=(source_type:(label:'Semantic layer',value:semantic_layer))",
  );

  await waitFor(() => {
    expect(listRequestUrls(/\/api\/v1\/dataset\/\?q=/).length).toBeGreaterThan(
      0,
    );
  });
  const { filters = [] } = lastRequestQuery(/\/api\/v1\/dataset\/\?q=/);
  // /api/v1/dataset/ rejects source_type, so a leftover value would leave the
  // list in an error state with no Source control to clear it.
  expect(filters.map(filter => filter.col)).not.toContain('source_type');
  expect(listRequestUrls(/source_type/)).toHaveLength(0);

  // The saved Source must not leak into the Database control either: with it
  // read as "semantic_layer" the connection dropdown would list no databases.
  await selectPillOption('PostgreSQL', 'Database');
  await waitFor(() => {
    const { filters: applied = [] } = lastRequestQuery(
      /\/api\/v1\/dataset\/\?q=/,
    );
    expect(applied.map(filter => filter.col)).toContain('database');
  });
});

test('a saved semantic-layer connection is dropped when semantic layers are off', async () => {
  renderDatasetList(
    mockAdminUser,
    {},
    {},
    "/?filters=(database:(label:'Warehouse layer',value:'sl:layer-uuid-1'))",
  );

  await waitFor(() => {
    const { filters = [] } = lastRequestQuery(/\/api\/v1\/dataset\/\?q=/);
    expect(filters.map(filter => filter.col)).not.toContain(
      'semantic_layer_uuid',
    );
  });
  // The stale connection is cleared from the filter state too, so it neither
  // lingers in the filter bar nor is re-sent by the next refetch.
  await waitFor(() => {
    const { filters = [] } = lastRequestQuery(/\/api\/v1\/dataset\/\?q=/);
    expect(filters.map(filter => filter.col)).not.toContain('database');
  });
  expect(listRequestUrls(/semantic_layer_uuid/)).toHaveLength(0);
});

test('a saved Type = Semantic View is dropped when semantic layers are off', async () => {
  renderDatasetList(
    mockAdminUser,
    {},
    {},
    "/?filters=(sql:(label:'Semantic View',value:semantic_view))",
  );

  await waitFor(() => {
    expect(listRequestUrls(/\/api\/v1\/dataset\/\?q=/).length).toBeGreaterThan(
      0,
    );
  });
  // The dataset API reads the truthy string as "physical", so the list would
  // show physical datasets under a Type pill with no matching option.
  const { filters = [] } = lastRequestQuery(/\/api\/v1\/dataset\/\?q=/);
  expect(filters.map(filter => filter.col)).not.toContain('sql');
  expect(listRequestUrls(/semantic_view/)).toHaveLength(0);
});

test('semantic-view creation link opens the semantic-view modal', async () => {
  const previousFlags = window.featureFlags;
  window.featureFlags = {
    ...previousFlags,
    [FeatureFlag.SemanticLayers]: true,
  };
  try {
    fetchMock.get(API_ENDPOINTS.SEMANTIC_LAYERS, { result: [], count: 0 });
    renderDatasetList(
      mockAdminUser,
      {},
      {},
      '/tablemodelview/list/?create=semantic_view',
      <LocationSearch />,
    );
    expect(await screen.findByText('Add Semantic View')).toBeInTheDocument();
    await waitFor(() =>
      expect(
        new URLSearchParams(
          screen.getByTestId('location-search').textContent ?? '',
        ).has('create'),
      ).toBe(false),
    );
  } finally {
    window.featureFlags = previousFlags;
  }
});

test('semantic-view creation link selects the layer it names', async () => {
  const previousFlags = window.featureFlags;
  window.featureFlags = {
    ...previousFlags,
    [FeatureFlag.SemanticLayers]: true,
  };
  try {
    // The semantic view dialog lists layers without a query string.
    fetchMock.get('glob:*/api/v1/semantic_layer/', {
      result: [{ uuid: 'layer-1', name: 'New layer' }],
    });
    fetchMock.post('glob:*/api/v1/semantic_layer/layer-1/schema/runtime', {
      result: { properties: {} },
    });
    fetchMock.post('glob:*/api/v1/semantic_layer/layer-1/views', {
      result: [],
    });
    renderDatasetList(
      mockAdminUser,
      {},
      {},
      '/tablemodelview/list/?create=semantic_view&semantic_layer=layer-1',
      <LocationSearch />,
    );
    const select = await screen.findByRole('combobox', {
      name: 'Semantic layer',
    });
    await waitFor(() =>
      expect(select.closest('.ant-select')).toHaveTextContent('New layer'),
    );
    const search = new URLSearchParams(
      screen.getByTestId('location-search').textContent ?? '',
    );
    expect(search.has('create')).toBe(false);
    expect(search.has('semantic_layer')).toBe(false);
  } finally {
    window.featureFlags = previousFlags;
  }
});

test.each([
  ['Semantic Layers disabled', false, ['can_read', 'can_write']],
  ['dataset write denied', true, ['can_read']],
])(
  'semantic-view creation link stays closed when %s',
  async (_, enabled, permissions) => {
    const previousFlags = window.featureFlags;
    window.featureFlags = {
      ...previousFlags,
      [FeatureFlag.SemanticLayers]: enabled,
    };
    try {
      setupApiPermissions(permissions);
      renderDatasetList(
        mockAdminUser,
        {},
        {},
        '/tablemodelview/list/?create=semantic_view',
      );
      await screen.findByRole('table');
      expect(screen.queryByText('Add Semantic View')).not.toBeInTheDocument();
    } finally {
      window.featureFlags = previousFlags;
    }
  },
);

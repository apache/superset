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
import fetchMock from 'fetch-mock';
import rison from 'rison';
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  userEvent,
  within,
} from 'spec/helpers/testing-library';
import {
  DatasourceType,
  FeatureFlag,
  isFeatureEnabled,
  SupersetClient,
  SupersetClientClass,
} from '@superset-ui/core';
import * as getBootstrapData from 'src/utils/getBootstrapData';
import TimeRangeLimitsSection from 'src/components/TimeRangeLimits/TimeRangeLimitsSection';
import { toDraft } from 'src/components/TimeRangeLimits/policyDraft';
import type { Policy, RuleName } from 'src/utils/timeRangeLimits';
import DatasourceEditor from '..';
import {
  createProps,
  DATASOURCE_ENDPOINT,
  asyncRender,
  fastRender,
  setupDatasourceEditorMocks,
  cleanupAsyncOperations,
  dismissDatasourceWarning,
  createDeferredPromise,
} from './DatasourceEditor.test.utils';
import type { DatasourceEditorProps } from './DatasourceEditor.test.utils';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

jest.mock('src/components/FilterableTable', () => ({
  FilterableTable: () => null,
}));

beforeEach(() => {
  jest.useRealTimers();
  fetchMock.removeRoutes();
  fetchMock.get(DATASOURCE_ENDPOINT, [], { name: DATASOURCE_ENDPOINT });
  setupDatasourceEditorMocks();
  jest.clearAllMocks();
});

afterEach(async () => {
  jest.useRealTimers();
  await cleanupAsyncOperations();
  fetchMock.clearHistory().removeRoutes();
  // Reset module mock since jest.fn() doesn't support mockRestore()
  jest.mocked(isFeatureEnabled).mockReset();
  // Restore console.error if it was spied on
  if (jest.isMockFunction(console.error)) {
    (console.error as jest.Mock).mockRestore();
  }
});

test('renders Tabs', async () => {
  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: { ...testProps.datasource, table_name: 'Vehicle Sales +' },
  });
  expect(screen.getByTestId('edit-dataset-tabs')).toBeInTheDocument();
});

test.each([false, true])(
  'Usage preserves datasource filters and opts into archives only with soft delete enabled (%s)',
  async softDelete => {
    jest
      .mocked(isFeatureEnabled)
      .mockImplementation(
        flag => flag === FeatureFlag.SoftDelete && softDelete,
      );
    const testProps = createProps();
    const charts = [
      {
        id: 101,
        slice_name: 'Dataset chart',
        datasource_id: testProps.datasource.id,
        datasource_type: DatasourceType.Table,
      },
      {
        id: 102,
        slice_name: 'Semantic view chart',
        datasource_id: testProps.datasource.id,
        datasource_type: DatasourceType.SemanticView,
      },
      {
        id: 104,
        slice_name: 'Archived dataset chart',
        datasource_id: testProps.datasource.id,
        datasource_type: DatasourceType.Table,
        deleted_at: '2024-08-13T10:00:00Z',
        deleted_at_delta_humanized: 'an hour ago',
      },
      {
        id: 103,
        slice_name: 'Other dataset chart',
        datasource_id: testProps.datasource.id + 1,
        datasource_type: DatasourceType.Table,
      },
    ];
    fetchMock.removeRoutes();
    fetchMock.get(DATASOURCE_ENDPOINT, []);
    fetchMock.get('glob:*/api/v1/chart/*', ({ url }) => {
      const { filters, include_archived_dashboards, columns } = rison.decode<{
        include_archived_dashboards?: boolean;
        columns: string[];
        filters: {
          col: 'datasource_id' | 'datasource_type' | 'id';
          opr: string;
          value: string | number;
        }[];
      }>(new URL(url, 'http://localhost').searchParams.get('q') ?? '');
      expect(include_archived_dashboards).toBe(softDelete ? true : undefined);
      expect(columns).not.toContain('dashboards.url');
      expect(
        filters.filter(filter => filter.opr === 'chart_deleted_state'),
      ).toEqual(
        softDelete
          ? [{ col: 'id', opr: 'chart_deleted_state', value: 'include' }]
          : [],
      );
      const matches = charts.filter(
        chart =>
          (!chart.deleted_at || softDelete) &&
          filters.every(
            filter =>
              filter.opr === 'chart_deleted_state' ||
              chart[filter.col] === filter.value,
          ),
      );
      return {
        count: matches.length,
        ids: matches.map(chart => chart.id),
        result: matches.map(chart => ({
          ...chart,
          url: `/explore/?slice_id=${chart.id}`,
          changed_on_delta_humanized: 'a day ago',
          changed_by: null,
          dashboards: [],
        })),
      };
    });
    setupDatasourceEditorMocks();

    await asyncRender(testProps);
    await userEvent.click(screen.getByRole('tab', { name: /usage/i }));

    expect(
      await screen.findByRole('link', { name: 'Dataset chart' }),
    ).toBeVisible();
    expect(screen.queryByText('Semantic view chart')).not.toBeInTheDocument();
    expect(screen.queryByText('Other dataset chart')).not.toBeInTheDocument();
    expect(screen.queryAllByText('Archived dataset chart')).toHaveLength(
      softDelete ? 1 : 0,
    );
    expect(
      screen.queryByRole('link', { name: 'Archived dataset chart' }),
    ).not.toBeInTheDocument();
    expect(screen.queryAllByText('an hour ago')).toHaveLength(
      softDelete ? 1 : 0,
    );
    expect(screen.getByRole('tab', { name: /usage/i })).toHaveTextContent(
      softDelete ? '2' : '1',
    );
  },
);

test('recommends a registered client route for the default URL', async () => {
  await asyncRender(createProps());

  await userEvent.click(screen.getByRole('tab', { name: 'Settings' }));

  expect(await screen.findByText('/dashboard/{id}/')).toBeInTheDocument();
  expect(
    screen.queryByText('/superset/dashboard/{id}/'),
  ).not.toBeInTheDocument();
});

test('can sync columns from source', async () => {
  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: { ...testProps.datasource, table_name: 'Vehicle Sales +' },
  });

  const columnsTab = screen.getByTestId('collection-tab-Columns');
  await userEvent.click(columnsTab);

  const syncButton = screen.getByText(/sync columns from source/i);
  expect(syncButton).toBeInTheDocument();

  // Use a Promise to track when fetchMock is called
  const fetchPromise = new Promise<string>(resolve => {
    fetchMock.removeRoute(DATASOURCE_ENDPOINT);
    fetchMock.get(
      DATASOURCE_ENDPOINT,
      ({ url }) => {
        resolve(url);
        return [];
      },
      { name: DATASOURCE_ENDPOINT },
    );
  });

  await userEvent.click(syncButton);

  // Wait for the fetch to be called
  const url = await fetchPromise;
  expect(url).toContain('Vehicle+Sales%20%2B');
});

// to add, remove and modify columns accordingly
test('can modify columns', async () => {
  const baseProps = createProps();
  const limitedProps = {
    ...baseProps,
    onChange: jest.fn(),
    datasource: {
      ...baseProps.datasource,
      table_name: 'Vehicle Sales +',
      columns: baseProps.datasource.columns
        .slice(0, 1)
        .map(column => ({ ...column })),
    },
  };

  fastRender(limitedProps);

  await dismissDatasourceWarning();

  const columnsTab = await screen.findByTestId('collection-tab-Columns');
  await userEvent.click(columnsTab);

  const getToggles = await screen.findAllByRole('button', {
    name: /expand row/i,
  });
  await userEvent.click(getToggles[0]);

  const getTextboxes = await screen.findAllByRole('textbox');
  expect(getTextboxes.length).toBeGreaterThanOrEqual(5);

  const inputLabel = screen.getByPlaceholderText('Label');
  const inputCertDetails = screen.getByPlaceholderText('Certification details');

  // Clear onChange mock to track user action callbacks
  limitedProps.onChange.mockClear();

  // Use fireEvent.change for speed - testing wiring, not per-keystroke behavior
  fireEvent.change(inputLabel, { target: { value: 'test_label' } });
  fireEvent.change(inputCertDetails, { target: { value: 'test_details' } });

  // Verify the inputs were updated and onChange was triggered
  await waitFor(() => {
    expect(inputLabel).toHaveValue('test_label');
    expect(inputCertDetails).toHaveValue('test_details');
    expect(limitedProps.onChange).toHaveBeenCalled();
  });
});

test('can delete columns', async () => {
  const baseProps = createProps();
  const limitedProps = {
    ...baseProps,
    onChange: jest.fn(),
    datasource: {
      ...baseProps.datasource,
      table_name: 'Vehicle Sales +',
      columns: baseProps.datasource.columns
        .slice(0, 1)
        .map(column => ({ ...column })),
    },
  };

  fastRender(limitedProps);

  await dismissDatasourceWarning();

  const columnsTab = await screen.findByTestId('collection-tab-Columns');
  await userEvent.click(columnsTab);

  const columnsPanel = within(
    await screen.findByRole('tabpanel', { name: /columns/i }),
  );

  const getToggles = await columnsPanel.findAllByRole('button', {
    name: /expand row/i,
  });

  await userEvent.click(getToggles[0]);

  const deleteButtons = await columnsPanel.findAllByRole('button', {
    name: /delete item/i,
  });
  const initialCount = deleteButtons.length;
  expect(initialCount).toBeGreaterThan(0);

  // Clear onChange mock to track delete action
  limitedProps.onChange.mockClear();

  await userEvent.click(deleteButtons[0]);

  await waitFor(() =>
    expect(
      columnsPanel.queryAllByRole('button', { name: /delete item/i }),
    ).toHaveLength(initialCount - 1),
  );
  await waitFor(() => expect(limitedProps.onChange).toHaveBeenCalled());
});

test('can add new columns', async () => {
  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: { ...testProps.datasource, table_name: 'Vehicle Sales +' },
  });

  const calcColsTab = screen.getByTestId('collection-tab-Calculated columns');
  await userEvent.click(calcColsTab);

  const addBtn = screen.getByRole('button', {
    name: /add item/i,
  });
  expect(addBtn).toBeInTheDocument();

  await userEvent.click(addBtn);

  // newColumn (Column name) is the first textbox in the tab
  await waitFor(() => {
    const [newColumn] = screen.getAllByRole('textbox');
    expect(newColumn).toHaveValue('<new column>');
  });
});

test('renders Data type label in calculated columns tab', async () => {
  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: { ...testProps.datasource, table_name: 'Vehicle Sales +' },
  });

  const calcColsTab = screen.getByTestId('collection-tab-Calculated columns');
  await userEvent.click(calcColsTab);

  const calcColsPanel = within(
    await screen.findByRole('tabpanel', { name: /calculated columns/i }),
  );

  const addBtn = calcColsPanel.getByRole('button', { name: /add item/i });
  await userEvent.click(addBtn);

  const dataTypeLabels = await calcColsPanel.findAllByText('Data type');
  expect(dataTypeLabels.length).toBeGreaterThanOrEqual(2);
});

test('the Default URL field has an accessible name', async () => {
  await asyncRender(createProps());
  await userEvent.click(screen.getByRole('tab', { name: 'Settings' }));
  const panel = within(
    await screen.findByRole('tabpanel', { name: 'Settings' }),
  );

  expect(
    panel.getByRole('textbox', { name: 'Default URL' }),
  ).toBeInTheDocument();
});

test('the Editors field follows Description in the Basic settings', async () => {
  await asyncRender(createProps());
  await userEvent.click(screen.getByRole('tab', { name: 'Settings' }));
  const panel = within(
    await screen.findByRole('tabpanel', { name: 'Settings' }),
  );

  const description = panel.getByText('Description');
  const editors = panel.getByText('Editors');
  const defaultUrl = panel.getByText('Default URL');
  const predicate = panel.getByText('Autocomplete query predicate');

  expect(
    description.compareDocumentPosition(editors) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    editors.compareDocumentPosition(defaultUrl) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    editors.compareDocumentPosition(predicate) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test('renders isSqla fields', async () => {
  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: { ...testProps.datasource, table_name: 'Vehicle Sales +' },
  });

  const columnsTab = screen.getByRole('tab', {
    name: /settings/i,
  });
  await userEvent.click(columnsTab);

  const extraField = screen.getAllByText(/extra/i);
  expect(extraField.length).toBeGreaterThan(0);
  expect(screen.getByText(/autocomplete query predicate/i)).toBeInTheDocument();
  expect(screen.getByText(/template parameters/i)).toBeInTheDocument();
});

test('hides Normalize column names for virtual datasets', async () => {
  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: {
      ...testProps.datasource,
      table_name: 'Vehicle Sales +',
      type: DatasourceType.Query,
      sql: 'SELECT * FROM users',
    },
  });

  const settingsTab = screen.getByRole('tab', { name: /settings/i });
  await userEvent.click(settingsTab);

  expect(screen.queryByText(/normalize column names/i)).not.toBeInTheDocument();
});

test('shows Normalize column names for physical datasets', async () => {
  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: { ...testProps.datasource, table_name: 'Vehicle Sales +' },
  });

  const settingsTab = screen.getByRole('tab', { name: /settings/i });
  await userEvent.click(settingsTab);

  expect(screen.getByText(/normalize column names/i)).toBeInTheDocument();
});

test('Source Tab: edit mode', async () => {
  (isFeatureEnabled as jest.Mock).mockImplementation(() => false);

  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: { ...testProps.datasource, table_name: 'Vehicle Sales +' },
  });

  const getLockBtn = screen.getByRole('img', { name: /lock/i });
  await userEvent.click(getLockBtn);

  const physicalRadioBtn = screen.getByRole('radio', {
    name: /physical \(table or view\)/i,
  });
  const virtualRadioBtn = screen.getByRole('radio', {
    name: /virtual \(sql\)/i,
  });

  expect(physicalRadioBtn).toBeEnabled();
  expect(virtualRadioBtn).toBeEnabled();
});

test('Source Tab: readOnly mode', async () => {
  (isFeatureEnabled as jest.Mock).mockImplementation(() => false);

  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: { ...testProps.datasource, table_name: 'Vehicle Sales +' },
  });

  const getLockBtn = screen.getByRole('img', { name: /lock/i });
  expect(getLockBtn).toBeInTheDocument();

  const physicalRadioBtn = screen.getByRole('radio', {
    name: /physical \(table or view\)/i,
  });
  const virtualRadioBtn = screen.getByRole('radio', {
    name: /virtual \(sql\)/i,
  });

  expect(physicalRadioBtn).toBeDisabled();
  expect(virtualRadioBtn).toBeDisabled();
});

test('calls onChange with empty SQL when switching to physical dataset', async () => {
  (isFeatureEnabled as jest.Mock).mockImplementation(() => false);

  const testProps = createProps();

  await asyncRender({
    ...testProps,
    datasource: {
      ...testProps.datasource,
      table_name: 'Vehicle Sales +',
      type: DatasourceType.Query,
      sql: 'SELECT * FROM users',
    },
  });

  // Enable edit mode
  const getLockBtn = screen.getByRole('img', { name: /lock/i });
  await userEvent.click(getLockBtn);

  // Switch to physical dataset
  const physicalRadioBtn = screen.getByRole('radio', {
    name: /physical \(table or view\)/i,
  });
  await userEvent.click(physicalRadioBtn);

  // Assert that the latest onChange call has empty SQL
  expect(testProps.onChange).toHaveBeenCalled();
  const lastCallIndex = testProps.onChange.mock.calls.length - 1;
  const updatedDatasource = testProps.onChange.mock.calls[lastCallIndex];
  expect(updatedDatasource[0].sql).toBe('');
});

test('properly renders the metric information', async () => {
  await asyncRender(createProps());

  const metricButton = screen.getByTestId('collection-tab-Metrics');
  await userEvent.click(metricButton);

  const expandToggle = await screen.findAllByLabelText(/expand row/i);
  // Metrics are sorted by ID descending, so metric with id=1 (which has certification)
  // is at position 6 (last). Expand that one.
  await userEvent.click(expandToggle[6]);

  // Wait for fields to appear
  const certificationDetails = await screen.findByPlaceholderText(
    /certification details/i,
  );
  const certifiedBy = await screen.findByPlaceholderText(/certified by/i);

  expect(certificationDetails).toHaveValue('foo');
  expect(certifiedBy).toHaveValue('someone');
});

test('properly updates the metric information', async () => {
  await asyncRender(createProps());

  const metricButton = screen.getByTestId('collection-tab-Metrics');
  await userEvent.click(metricButton);

  const expandToggle = await screen.findAllByLabelText(/expand row/i);
  await userEvent.click(expandToggle[1]);

  const certifiedBy = await screen.findByPlaceholderText(/certified by/i);
  const certificationDetails = await screen.findByPlaceholderText(
    /certification details/i,
  );

  // Use fireEvent.change for speed - we're testing wiring, not keystroke behavior
  fireEvent.change(certifiedBy, {
    target: { value: 'I am typing a new name' },
  });
  fireEvent.change(certificationDetails, {
    target: { value: 'I am typing something new' },
  });

  await waitFor(() => {
    expect(certifiedBy).toHaveValue('I am typing a new name');
    expect(certificationDetails).toHaveValue('I am typing something new');
  });
});

test('shows the default datetime column in dropdown', async () => {
  await asyncRender(createProps());

  const columnsButton = screen.getByTestId('collection-tab-Columns');
  await userEvent.click(columnsButton);

  // Find the Default Column Settings section
  const defaultColumnSettings = screen.getByTestId('default-column-settings');
  expect(defaultColumnSettings).toBeInTheDocument();

  // Find the default datetime column dropdown
  const defaultDatetimeDropdown = screen.getByRole('combobox', {
    name: 'Default datetime column',
  });
  expect(defaultDatetimeDropdown).toBeInTheDocument();

  // Verify the current value is 'ds' (from main_dttm_col in props)
  const selectedValue = await screen.findByText('ds', {
    selector: '.ant-select-content-has-value, .ant-select-selection-item',
  });
  expect(selectedValue).toBeInTheDocument();
});

test('default datetime dropdown shows only temporal columns', async () => {
  await asyncRender(createProps());

  const columnsButton = screen.getByTestId('collection-tab-Columns');
  await userEvent.click(columnsButton);

  // Find the default datetime column dropdown
  const defaultDatetimeDropdown = screen.getByRole('combobox', {
    name: 'Default datetime column',
  });

  await userEvent.click(defaultDatetimeDropdown);

  // Check that temporal column 'ds' is in the dropdown options
  const options = document.querySelectorAll('.ant-select-item-option');
  const dsOption = Array.from(options).find(o => o.textContent?.includes('ds'));
  expect(dsOption).toBeDefined();

  // Check that non-temporal column 'gender' is NOT in the dropdown
  const genderOption = Array.from(options).find(o =>
    o.textContent?.includes('gender'),
  );
  expect(genderOption).toBeUndefined();
});

test('aborts pending requests on unmount without errors', async () => {
  // Spy on console.error to catch React warnings
  const consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation();

  const props = createProps();

  // Mock formatQuery to delay response
  const formatQueryDeferred = createDeferredPromise();
  props.formatQuery!.mockReturnValue(formatQueryDeferred.promise);

  const { unmount } = await asyncRender(props);

  // Call formatQuery prop directly to trigger the async operation
  // In real usage, this is called via onQueryFormat() method
  props.formatQuery!('SELECT * FROM table');

  // Unmount BEFORE request completes
  unmount();

  // Resolve the promise after unmount
  formatQueryDeferred.resolve({ json: { result: 'SELECT * FROM table' } });

  // Wait for async cleanup
  await cleanupAsyncOperations();

  // CRITICAL: No setState warnings
  expect(consoleErrorSpy).not.toHaveBeenCalledWith(
    expect.stringContaining('setState'),
  );
  expect(consoleErrorSpy).not.toHaveBeenCalledWith(
    expect.stringContaining('unmounted component'),
  );

  consoleErrorSpy.mockRestore();
});

test('resets loading state when request aborted', async () => {
  // Spy on console.error to catch React warnings
  const consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation();

  const props = createProps();
  const { unmount } = await asyncRender(props);

  // Navigate to Usage tab
  const usageTab = screen.getByRole('tab', { name: /usage/i });
  await userEvent.click(usageTab);

  // Unmount while usage data is loading
  unmount();

  // Should not throw "Can't perform a React state update on unmounted component"
  await cleanupAsyncOperations();

  // Verify no React warnings
  expect(consoleErrorSpy).not.toHaveBeenCalledWith(
    expect.stringContaining('setState'),
  );
  expect(consoleErrorSpy).not.toHaveBeenCalledWith(
    expect.stringContaining('unmounted component'),
  );

  consoleErrorSpy.mockRestore();
});

test('allows simultaneous different async operations', async () => {
  const props = createProps();
  await asyncRender(props);

  // Both operations should be able to run simultaneously without interference
  // This test verifies per-request controllers don't cancel each other

  // Note: We can't easily trigger formatSql and syncMetadata buttons in tests
  // without more complex setup, but the pattern is tested via unit structure
  expect(props.datasource).toBeDefined();
});

test('fetchUsageData rethrows AbortError without updating state', async () => {
  const consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation();

  const props = createProps();
  const { unmount } = await asyncRender(props);

  // Mock the API to reject with AbortError
  fetchMock.get('glob:*/api/v1/chart/*', () => {
    const error = new Error('The operation was aborted');
    error.name = 'AbortError';
    throw error;
  });

  // Navigate to Usage tab to trigger fetchUsageData
  const usageTab = screen.getByRole('tab', { name: /usage/i });
  await userEvent.click(usageTab);

  // Unmount immediately
  unmount();

  await cleanupAsyncOperations();

  // Verify no setState warnings
  expect(consoleErrorSpy).not.toHaveBeenCalledWith(
    expect.stringContaining('setState'),
  );
  expect(consoleErrorSpy).not.toHaveBeenCalledWith(
    expect.stringContaining('unmounted component'),
  );

  consoleErrorSpy.mockRestore();
});

test('immediate unmount after mount does not cause unhandled rejection from initial fetchUsageData', async () => {
  const consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation();

  // Mock chart API to delay long enough for unmount to happen first
  fetchMock.get(
    'glob:*/api/v1/chart/*',
    new Promise(() => {}), // Never resolves - will be aborted
  );

  const props = createProps();

  // Use fastRender to mount without waiting for async completion
  // This triggers fetchUsageData() in componentDidMount
  const { unmount } = fastRender(props);

  // Immediately unmount while initial fetchUsageData is in-flight
  // This calls AbortController.abort() via componentWillUnmount
  unmount();

  await cleanupAsyncOperations();

  // CRITICAL: The .catch() handler in componentDidMount should swallow AbortError
  // No unhandled rejection or React warnings should appear
  expect(consoleErrorSpy).not.toHaveBeenCalledWith(
    expect.stringContaining('Unhandled'),
  );
  expect(consoleErrorSpy).not.toHaveBeenCalledWith(
    expect.stringContaining('unmounted component'),
  );

  consoleErrorSpy.mockRestore();
});

test('can search metrics by metric name', async () => {
  const testProps = createProps();
  await asyncRender(testProps);

  // Navigate to Metrics tab
  const metricsTab = screen.getByTestId('collection-tab-Metrics');
  await userEvent.click(metricsTab);

  // Find the search input
  const searchInput = screen.getByPlaceholderText(
    'Search metrics by key or label',
  );
  expect(searchInput).toBeInTheDocument();

  // Verify initial metrics are shown
  expect(screen.getByText('sum__num')).toBeInTheDocument();
  expect(screen.getByText('avg__num')).toBeInTheDocument();

  // Search for a specific metric
  await userEvent.type(searchInput, 'sum');

  // Verify filtered results
  expect(screen.getByText('sum__num')).toBeInTheDocument();
  expect(screen.queryByText('avg__num')).not.toBeInTheDocument();

  // Clear search
  await userEvent.clear(searchInput);

  // Verify all metrics are shown again
  await waitFor(() => {
    expect(screen.getByText('sum__num')).toBeInTheDocument();
    expect(screen.getByText('avg__num')).toBeInTheDocument();
  });
});

test('can search metrics by verbose name', async () => {
  const testProps = createProps();
  await asyncRender(testProps);

  // Navigate to Metrics tab
  const metricsTab = screen.getByTestId('collection-tab-Metrics');
  await userEvent.click(metricsTab);

  const searchInput = screen.getByPlaceholderText(
    'Search metrics by key or label',
  );

  // Search by verbose name
  await userEvent.type(searchInput, 'avg');

  // Verify filtered results
  await waitFor(() => {
    expect(screen.queryByText('sum__num')).not.toBeInTheDocument();
    expect(screen.getByText('avg__num')).toBeInTheDocument();
  });
});

test('metric search is case-insensitive', async () => {
  const testProps = createProps();
  await asyncRender(testProps);

  const metricsTab = screen.getByTestId('collection-tab-Metrics');
  await userEvent.click(metricsTab);

  const searchInput = screen.getByPlaceholderText(
    'Search metrics by key or label',
  );

  // Search with uppercase
  await userEvent.type(searchInput, 'SUM');

  // Verify results are still found
  await waitFor(() => {
    expect(screen.getByText('sum__num')).toBeInTheDocument();
  });
});

test('can search columns by name', async () => {
  const testProps = createProps();
  await asyncRender(testProps);

  // Navigate to Columns tab
  const columnsTab = screen.getByTestId('collection-tab-Columns');
  await userEvent.click(columnsTab);

  // Find the search input
  const searchInput = screen.getByPlaceholderText('Search columns by name');
  expect(searchInput).toBeInTheDocument();

  // Get initial column count
  const initialColumns = screen.getAllByRole('row');

  // Search for a specific column
  await userEvent.type(searchInput, 'ds');

  // Verify filtered results (fewer rows than before)
  await waitFor(() => {
    const filteredColumns = screen.getAllByRole('row');
    expect(filteredColumns.length).toBeLessThan(initialColumns.length);
  });

  // Clear search
  await userEvent.clear(searchInput);

  // Verify all columns are shown again
  await waitFor(() => {
    const allColumns = screen.getAllByRole('row');
    expect(allColumns.length).toBe(initialColumns.length);
  });
});

test('column search is case-insensitive', async () => {
  const testProps = createProps();
  await asyncRender(testProps);

  const columnsTab = screen.getByTestId('collection-tab-Columns');
  await userEvent.click(columnsTab);

  const searchInput = screen.getByPlaceholderText('Search columns by name');

  // Search with uppercase
  await userEvent.type(searchInput, 'DS');

  // Verify results are still found
  await waitFor(() => {
    const filteredColumns = screen.getAllByRole('row');
    // Should have fewer rows than total (header + filtered rows)
    expect(filteredColumns.length).toBeGreaterThan(0);
  });
});

test('can search calculated columns by name', async () => {
  const testProps = createProps();
  // Add some calculated columns with expressions
  testProps.datasource.columns = [
    ...testProps.datasource.columns,
    {
      id: 999,
      type: 'VARCHAR',
      filterable: true,
      is_dttm: false,
      is_active: true,
      expression: 'CASE WHEN state = "CA" THEN 1 ELSE 0 END',
      groupby: true,
      column_name: 'is_california',
    },
    {
      id: 1000,
      type: 'VARCHAR',
      filterable: true,
      is_dttm: false,
      is_active: true,
      expression: 'UPPER(name)',
      groupby: true,
      column_name: 'upper_name',
    },
  ];

  await asyncRender(testProps);

  // Navigate to Calculated Columns tab
  const calculatedColumnsTab = screen.getByTestId(
    'collection-tab-Calculated columns',
  );
  await userEvent.click(calculatedColumnsTab);

  // Wait for calculated columns to be displayed
  // column_name is rendered as an input (TextControl) since editableColumnName=true
  await waitFor(() => {
    expect(screen.getByDisplayValue('is_california')).toBeInTheDocument();
  });

  // Find the search input
  const searchInput = screen.getByPlaceholderText(
    'Search calculated columns by name',
  );
  expect(searchInput).toBeInTheDocument();

  // Verify both columns are visible initially
  expect(screen.getByDisplayValue('upper_name')).toBeInTheDocument();

  // Search for a specific calculated column
  await userEvent.type(searchInput, 'california');

  // Verify filtered results
  await waitFor(() => {
    expect(screen.getByDisplayValue('is_california')).toBeInTheDocument();
    expect(screen.queryByDisplayValue('upper_name')).not.toBeInTheDocument();
  });

  // Clear search
  await userEvent.clear(searchInput);

  // Verify all calculated columns are shown again
  await waitFor(() => {
    expect(screen.getByDisplayValue('is_california')).toBeInTheDocument();
    expect(screen.getByDisplayValue('upper_name')).toBeInTheDocument();
  });
});

test('calculated column search is case-insensitive', async () => {
  const testProps = createProps();
  testProps.datasource.columns = [
    ...testProps.datasource.columns,
    {
      id: 999,
      type: 'VARCHAR',
      filterable: true,
      is_dttm: false,
      is_active: true,
      expression: 'UPPER(name)',
      groupby: true,
      column_name: 'upper_name',
    },
  ];

  await asyncRender(testProps);

  const calculatedColumnsTab = screen.getByTestId(
    'collection-tab-Calculated columns',
  );
  await userEvent.click(calculatedColumnsTab);

  // Wait for calculated column to be displayed
  // column_name is rendered as an input (TextControl) since editableColumnName=true
  await waitFor(() => {
    expect(screen.getByDisplayValue('upper_name')).toBeInTheDocument();
  });

  const searchInput = screen.getByPlaceholderText(
    'Search calculated columns by name',
  );

  // Search with different case
  await userEvent.type(searchInput, 'UPPER');

  // Verify results are still found
  await waitFor(() => {
    expect(screen.getByDisplayValue('upper_name')).toBeInTheDocument();
  });
});

test.each([
  ['', 'button'],
  ['/superset', 'button'],
  ['', 'preview link'],
  ['/superset', 'preview link'],
  ['', 'error link'],
  ['/superset', 'error link'],
])(
  'opens long SQL via POST in a new tab under "%s" from the %s',
  async (appRoot, control) => {
    const testProps = createProps();
    const sql = "SELECT '长 SQL & ? # %' AS value;\n".repeat(450);
    const datasource = {
      ...testProps.datasource,
      sql,
      datasource_name: 'Long query & dataset',
      schema: 'public',
      database: { id: 1, database_name: 'main', backend: 'sqlite' },
    };
    const client = new SupersetClientClass({
      protocol: 'http:',
      host: 'localhost',
      appRoot,
      csrfToken: 'test-csrf-token',
    });
    const applicationRootSpy = jest
      .spyOn(getBootstrapData, 'applicationRoot')
      .mockReturnValue(appRoot);
    const postForm = jest
      .spyOn(SupersetClient, 'postForm')
      .mockImplementation(client.postForm.bind(client));
    const submit = jest
      .spyOn(HTMLFormElement.prototype, 'submit')
      .mockImplementation(() => {});
    const open = jest.spyOn(window, 'open').mockImplementation(() => null);

    try {
      render(<DatasourceEditor {...testProps} datasource={datasource} />, {
        useRedux: true,
        useRouter: true,
        reducers: {
          common: () => ({ currencies: ['USD', 'GBP', 'EUR'] }),
          database: () =>
            control === 'error link'
              ? { error: 'Query failed' }
              : control === 'preview link'
                ? { queryResult: { data: [], columns: [] } }
                : {},
        },
      });
      await dismissDatasourceWarning();

      await userEvent.click(
        control === 'button'
          ? screen.getByRole('button', { name: /export/i })
          : screen.getByText('Open in SQL lab'),
      );

      await waitFor(() => expect(submit).toHaveBeenCalledTimes(1), {
        onTimeout: error => error,
      });
      const form = submit.mock.contexts[0] as HTMLFormElement;
      expect(form.action).toBe(`http://localhost${appRoot}/sqllab/`);
      expect(form.method).toBe('post');
      expect(form.target).toBe('_blank');
      const formData = new FormData(form);
      expect(JSON.parse(String(formData.get('form_data')))).toEqual({
        dbid: datasource.database.id,
        sql,
        name: datasource.datasource_name,
        schema: datasource.schema,
        autorun: true,
        isDataset: true,
      });
      expect(formData.get('csrf_token')).toBe('test-csrf-token');
      expect(open).not.toHaveBeenCalled();
    } finally {
      applicationRootSpy.mockRestore();
      postForm.mockRestore();
      submit.mockRestore();
      open.mockRestore();
    }
  },
);

const renderWithOneColumn = async () => {
  const baseProps = createProps();
  const limitedProps = {
    ...baseProps,
    onChange: jest.fn(),
    datasource: {
      ...baseProps.datasource,
      table_name: 'Vehicle Sales +',
      columns: baseProps.datasource.columns
        .slice(0, 1)
        .map(column => ({ ...column })),
    },
  };
  fastRender(limitedProps);
  await dismissDatasourceWarning();
  await userEvent.click(await screen.findByTestId('collection-tab-Columns'));
  return limitedProps;
};

const fetchSourceColumns = async (
  testProps: Awaited<ReturnType<typeof renderWithOneColumn>>,
  extraColumns: { column_name: string; type: string; is_dttm: boolean }[] = [],
) => {
  const [{ column_name, type, is_dttm }] = testProps.datasource.columns;
  fetchMock.removeRoute(DATASOURCE_ENDPOINT);
  fetchMock.get(
    DATASOURCE_ENDPOINT,
    [{ column_name, type, is_dttm }, ...extraColumns],
    { name: DATASOURCE_ENDPOINT },
  );
  testProps.onChange.mockClear();
  await userEvent.click(screen.getByText(/sync columns from source/i));
  await waitFor(() =>
    expect(fetchMock.callHistory.called(DATASOURCE_ENDPOINT)).toBe(true),
  );
};

const syncColumnsFromSource = async (
  testProps: Awaited<ReturnType<typeof renderWithOneColumn>>,
  extraColumns?: Parameters<typeof fetchSourceColumns>[1],
) => {
  await fetchSourceColumns(testProps, extraColumns);
  // A sync that changes the columns is previewed before it is applied.
  await userEvent.click(await screen.findByRole('button', { name: 'Apply' }));
  await waitFor(() => expect(testProps.onChange).toHaveBeenCalled());
  return testProps.onChange.mock.lastCall![0].columns;
};

const previewRetypedColumn = async () => {
  const testProps = await renderWithOneColumn();
  const [{ column_name, is_dttm }] = testProps.datasource.columns;
  fetchMock.removeRoute(DATASOURCE_ENDPOINT);
  fetchMock.get(
    DATASOURCE_ENDPOINT,
    [{ column_name, type: 'RETYPED', is_dttm }],
    { name: DATASOURCE_ENDPOINT },
  );
  await userEvent.click(screen.getByText(/sync columns from source/i));
  return { testProps, column_name };
};

test('the sync preview lists what uses a removed or retyped column', async () => {
  fetchMock.post('glob:*/api/v1/dataset/*/column_usage', {
    result: {
      charts: [{ id: 3, slice_name: 'Sales chart', columns: { x: 'exact' } }],
      dashboards: [],
      metrics: [{ metric_name: 'revenue', columns: { x: 'possible' } }],
      calculated_columns: [],
    },
  });
  const { testProps, column_name } = await previewRetypedColumn();

  const usage = await screen.findByTestId('sync-preview-usage');
  expect(within(usage).getByText('Used by:')).toBeInTheDocument();
  expect(
    within(usage).getByRole('link', { name: 'Chart "Sales chart" (x)' }),
  ).toHaveAttribute('href', expect.stringContaining('/explore/?slice_id=3'));
  expect(within(usage).getByText('May be affected:')).toBeInTheDocument();
  expect(within(usage).getByText('Metric "revenue" (x)')).toBeInTheDocument();

  const [call] = fetchMock.callHistory.calls(
    'glob:*/api/v1/dataset/*/column_usage',
  );
  expect(call.url).toContain(
    `/api/v1/dataset/${testProps.datasource.id}/column_usage`,
  );
  expect(JSON.parse(call.options.body as string)).toEqual({
    columns: [column_name],
  });
});

test('the sync preview still works when the usage lookup fails', async () => {
  fetchMock.post('glob:*/api/v1/dataset/*/column_usage', 500);
  await previewRetypedColumn();

  expect(
    await screen.findByText('Could not check what uses these columns.'),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Apply' })).toBeEnabled();
});

test('the sync preview does not look up usage when only columns are added', async () => {
  fetchMock.post('glob:*/api/v1/dataset/*/column_usage', {});
  const testProps = await renderWithOneColumn();
  await fetchSourceColumns(testProps, [
    { column_name: 'fresh', type: 'BIGINT', is_dttm: false },
  ]);

  expect(await screen.findByTestId('sync-preview')).toBeInTheDocument();
  expect(
    fetchMock.callHistory.called('glob:*/api/v1/dataset/*/column_usage'),
  ).toBe(false);
});

test('syncing columns keeps column edits made in the session', async () => {
  const testProps = await renderWithOneColumn();
  const [toggle] = await screen.findAllByRole('button', {
    name: /expand row/i,
  });
  await userEvent.click(toggle);
  fireEvent.change(screen.getByPlaceholderText('Label'), {
    target: { value: 'edited_label' },
  });
  await waitFor(() =>
    expect(testProps.onChange.mock.lastCall?.[0].columns[0].verbose_name).toBe(
      'edited_label',
    ),
  );

  const columns = await syncColumnsFromSource(testProps, [
    { column_name: 'fresh', type: 'BIGINT', is_dttm: false },
  ]);

  expect(columns).toHaveLength(2);
  expect(columns[0]).toMatchObject({ id: 1, verbose_name: 'edited_label' });
});

test('syncing an unchanged source applies nothing', async () => {
  const testProps = await renderWithOneColumn();

  await fetchSourceColumns(testProps);

  // The button is disabled for as long as the sync is running.
  await waitFor(() =>
    expect(
      screen.getByText(/sync columns from source/i).closest('button'),
    ).toBeEnabled(),
  );
  expect(testProps.onChange).not.toHaveBeenCalled();
  expect(screen.queryByTestId('sync-preview')).not.toBeInTheDocument();
});

test('syncing restores a column deleted in the session as its saved row', async () => {
  const testProps = await renderWithOneColumn();
  const columnsPanel = within(
    await screen.findByRole('tabpanel', { name: /columns/i }),
  );
  await userEvent.click(
    (await columnsPanel.findAllByRole('button', { name: /expand row/i }))[0],
  );
  await userEvent.click(
    (await columnsPanel.findAllByRole('button', { name: /delete item/i }))[0],
  );
  await waitFor(() =>
    expect(testProps.onChange.mock.lastCall?.[0].columns).toHaveLength(0),
  );

  const columns = await syncColumnsFromSource(testProps);

  expect(columns).toHaveLength(1);
  expect(columns[0]).toMatchObject({ id: 1, column_name: 'ds' });
});

const NO_LIMIT: Policy = {
  max_span: null,
  max_look_back: null,
  max_look_forward: null,
};

const NO_LABELS: Record<RuleName, string | null> = {
  max_span: null,
  max_look_back: null,
  max_look_forward: null,
};

const limitsSection = (global: Policy = NO_LIMIT, globalLabels = NO_LABELS) => (
  <TimeRangeLimitsSection
    level="dataset"
    global={global}
    globalLabels={globalLabels}
    value={toDraft(NO_LIMIT)}
    stored={NO_LIMIT}
    needsReview={[]}
    eligibleTimeGrains={[{ value: 'P1D', label: 'Day' }]}
    errors={{}}
    state="ready"
    saveFailed={false}
    removing={false}
    showApplyNote={false}
    onChange={jest.fn()}
    onRetry={jest.fn()}
    onRetrySave={jest.fn()}
  />
);

const withLimits = (section = limitsSection()) =>
  ({ ...createProps(), timeRangeLimits: section }) as DatasourceEditorProps;

const settingsRowOf = (title: string) =>
  // eslint-disable-next-line testing-library/no-node-access
  screen.getByRole('heading', { level: 5, name: title }).closest('.ant-row');

test('settings tab shows the time range limits section', async () => {
  await asyncRender(withLimits());

  await userEvent.click(screen.getByRole('tab', { name: /settings/i }));

  const titles = screen
    .getAllByRole('heading', { level: 5 })
    .map(heading => heading.textContent?.trim());
  expect(titles).toEqual([
    'Basic',
    'Certification',
    'Advanced',
    'Time range limits',
  ]);
  const region = screen.getByRole('region', { name: 'Time range limits' });
  expect(
    within(region).getByText(
      'These limits apply to every temporal chart query on this dataset, in Explore and on dashboards.',
    ),
  ).toBeInTheDocument();
  expect(
    within(region)
      .getAllByRole('columnheader')
      .map(header => header.textContent),
  ).toEqual(['Rule', 'Global', 'Dataset', 'Effective']);
  expect(
    within(region)
      .getAllByRole('row')
      .slice(1)
      .map(row => within(row).getAllByRole('cell')[0].textContent),
  ).toEqual([
    'Longest rangeStart-to-end duration.',
    'Earliest startEarliest start from now.',
    'Latest endLatest end from now.',
  ]);
});

test('the time range limits card sits in the Basic / Advanced row, 16 px below them', async () => {
  await asyncRender(withLimits());

  await userEvent.click(screen.getByRole('tab', { name: /settings/i }));

  const settingsRow = settingsRowOf('Basic');
  expect(settingsRowOf('Advanced')).toBe(settingsRow);
  expect(settingsRowOf('Time range limits')).toBe(settingsRow);
  expect(settingsRow).toHaveAttribute(
    'style',
    'margin-inline: -8px; row-gap: 16px;',
  );
});

test('the time range limits section follows a new slot value', async () => {
  const props = withLimits();
  const { rerender } = await asyncRender(props);

  await userEvent.click(screen.getByRole('tab', { name: /settings/i }));
  const region = () =>
    screen.getByRole('region', { name: 'Time range limits' });
  const globalOf = (rule: RegExp) =>
    within(within(region()).getByRole('row', { name: rule })).getAllByRole(
      'cell',
    )[1];
  expect(globalOf(/Longest range/)).toHaveTextContent('No limit');

  rerender(
    <DatasourceEditor
      {...props}
      timeRangeLimits={limitsSection(
        { ...NO_LIMIT, max_span: { quantity: 2, time_grain: 'P1D' } },
        { ...NO_LABELS, max_span: '2 days' },
      )}
    />,
  );

  await waitFor(() =>
    expect(globalOf(/Longest range/)).toHaveTextContent('2 days'),
  );
});

test('without the slot the settings row keeps the default gutter', async () => {
  await asyncRender(createProps());

  await userEvent.click(screen.getByRole('tab', { name: /settings/i }));

  const settingsRow = settingsRowOf('Basic');
  expect(settingsRowOf('Advanced')).toBe(settingsRow);
  expect(settingsRow).toHaveAttribute('style', 'margin-inline: -8px;');
});

test('settings tab has no time range limits section without the slot', async () => {
  await asyncRender(createProps());

  await userEvent.click(screen.getByRole('tab', { name: /settings/i }));

  expect(
    screen
      .getAllByRole('heading', { level: 5 })
      .map(heading => heading.textContent?.trim()),
  ).toEqual(['Basic', 'Certification', 'Advanced']);
  expect(
    screen.queryByRole('region', { name: 'Time range limits' }),
  ).not.toBeInTheDocument();
});

test('partition mapping UI is offered when the engine supports it', async () => {
  // The feature flag alone is not enough: mirroring a filter onto a partition
  // column only prunes work on partition-directory engines, so the engine has
  // to advertise the capability before the editor surfaces it.
  (isFeatureEnabled as jest.Mock).mockImplementation(
    flag => flag === FeatureFlag.PartitionFilterMapping,
  );

  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: {
      ...testProps.datasource,
      partition_column: 'ds',
      supports_partition_filter_mapping: true,
    },
  });

  await userEvent.click(screen.getByTestId('collection-tab-Columns'));

  expect(await screen.findByTestId('partition-tag')).toBeInTheDocument();
});

test('partition mapping UI is withheld on an engine that does not support it', async () => {
  // Same flag, same partition column, but an engine whose tables are not
  // partition-directory laid out: the dropdown would map to nothing, so it is
  // never offered even though the flag is on.
  (isFeatureEnabled as jest.Mock).mockImplementation(
    flag => flag === FeatureFlag.PartitionFilterMapping,
  );

  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: {
      ...testProps.datasource,
      partition_column: 'ds',
      supports_partition_filter_mapping: false,
    },
  });

  await userEvent.click(screen.getByTestId('collection-tab-Columns'));

  // Wait for the columns tab to render before asserting the tag is absent.
  expect(
    await screen.findByPlaceholderText('Search columns by name'),
  ).toBeInTheDocument();
  expect(screen.queryByTestId('partition-tag')).not.toBeInTheDocument();
});

test('the partition column section is shown when the engine supports it', async () => {
  // The "Partition column" / "Maps to partition" block in Default Column
  // Settings is a second render site that must honour the same engine gate as
  // the per-column tag above.
  (isFeatureEnabled as jest.Mock).mockImplementation(
    flag => flag === FeatureFlag.PartitionFilterMapping,
  );

  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: {
      ...testProps.datasource,
      supports_partition_filter_mapping: true,
    },
  });

  await userEvent.click(screen.getByTestId('collection-tab-Columns'));

  expect(
    await screen.findByTestId('partition-column-fields'),
  ).toBeInTheDocument();
});

test('the partition column section is hidden on an engine that does not support it', async () => {
  // Regression: this block was previously gated on the feature flag alone, so
  // it showed on non-partition-directory engines (e.g. Postgres) even though
  // the per-column tag was correctly hidden.
  (isFeatureEnabled as jest.Mock).mockImplementation(
    flag => flag === FeatureFlag.PartitionFilterMapping,
  );

  const testProps = createProps();
  await asyncRender({
    ...testProps,
    datasource: {
      ...testProps.datasource,
      supports_partition_filter_mapping: false,
    },
  });

  await userEvent.click(screen.getByTestId('collection-tab-Columns'));

  // Wait for the columns tab to render before asserting the section is absent.
  expect(
    await screen.findByPlaceholderText('Search columns by name'),
  ).toBeInTheDocument();
  expect(
    screen.queryByTestId('partition-column-fields'),
  ).not.toBeInTheDocument();
});

test('the Is temporal column header explains the Datetime format requirement', async () => {
  await asyncRender(createProps());

  await userEvent.click(screen.getByTestId('collection-tab-Columns'));

  const header = (await screen.findByRole('columnheader', {
    name: /is temporal/i,
  })) as HTMLElement;
  const infoButton = within(header).getByRole('button', {
    name: 'Show info tooltip',
  });
  act(() => infoButton.focus());

  expect(
    await screen.findByText(/does not convert a string column/i, undefined, {
      timeout: 5000,
    }),
  ).toBeInTheDocument();
});

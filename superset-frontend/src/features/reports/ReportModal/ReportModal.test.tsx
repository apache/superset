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
import {
  render,
  screen,
  userEvent,
  waitFor,
  createStore,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import { FeatureFlag, VizType, isFeatureEnabled } from '@superset-ui/core';
import getBootstrapData from 'src/utils/getBootstrapData';
import { DEFAULT_COMMON_BOOTSTRAP_DATA } from 'src/constants';
import type { BootstrapData } from 'src/types/bootstrapTypes';
import type { ReportsState } from './reducer';
import ReportModal from '.';

const bootstrapData = (
  common: Partial<BootstrapData['common']> = {},
): BootstrapData => ({
  common: {
    ...DEFAULT_COMMON_BOOTSTRAP_DATA,
    ...common,
  },
});

jest.mock('src/utils/getBootstrapData', () => ({
  __esModule: true,
  default: jest.fn(() => ({
    common: {
      conf: {},
      feature_flags: {},
      user_subject_id: 99,
      user_subjects: [99],
    },
  })),
}));

const mockedGetBootstrapData = getBootstrapData as jest.MockedFunction<
  typeof getBootstrapData
>;

const REPORT_ENDPOINT = 'glob:*/api/v1/report*';
fetchMock.get(REPORT_ENDPOINT, {}, { name: 'report-list' });

const NOOP = () => {};

const defaultProps = {
  addDangerToast: NOOP,
  addSuccessToast: NOOP,
  addReport: NOOP,
  onHide: NOOP,
  onReportAdd: NOOP,
  show: true,
  userEmail: 'test@test.com',
  dashboardId: 1,
  creationMethod: 'dashboards',
  chart: {
    sliceFormData: {
      viz_type: VizType.Table,
    },
  },
};

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const mockedIsFeatureEnabled = isFeatureEnabled as jest.Mock;

beforeEach(() => {
  mockedGetBootstrapData.mockReturnValue(
    bootstrapData({
      user_subject_id: 99,
      user_subjects: [99],
    }),
  );
  mockedIsFeatureEnabled.mockImplementation(
    featureFlag => featureFlag === FeatureFlag.AlertReports,
  );
});

// Routes registered inside individual tests. Several share a URL glob and
// fetch-mock answers with the first matching route, so cleanup lives here:
// a test that fails before its last line must not leave a route behind that
// shadows the routes of the tests after it.
const PER_TEST_ROUTES = [
  'post-subscribe',
  'post-subscribe-chart',
  'put-report-77',
  'put-report-42',
  'put-report-44',
  'put-chart-format',
  'put-chart-metadata',
  'put-chart-self',
  'post-chart-subscribe',
  'put-report-43',
  'post-fail',
  'post-retry',
  'notice-dashboard',
];

afterEach(() => {
  fetchMock.removeRoutes({ names: PER_TEST_ROUTES, includeFallback: false });
  fetchMock.modifyRoute('report-list', { response: {} });
  fetchMock.clearHistory();
});

test('inputs respond correctly', async () => {
  render(<ReportModal {...defaultProps} />, { useRedux: true });
  // ----- Report name textbox
  const reportNameTextbox = screen.getByTestId('report-name-test');
  expect(reportNameTextbox).toHaveDisplayValue('Weekly Report');
  await userEvent.clear(reportNameTextbox);
  await userEvent.type(reportNameTextbox, 'Report name text test');
  expect(reportNameTextbox).toHaveDisplayValue('Report name text test');

  // ----- Report description textbox
  const reportDescriptionTextbox = screen.getByTestId(
    'report-description-test',
  );
  expect(reportDescriptionTextbox).toHaveDisplayValue('');
  await userEvent.type(
    reportDescriptionTextbox,
    'Report description text test',
  );
  expect(reportDescriptionTextbox).toHaveDisplayValue(
    'Report description text test',
  );

  // ----- Crontab
  const crontabInputs = screen.getAllByRole('combobox');
  expect(crontabInputs).toHaveLength(5);
});

test('does not allow user to create a report without a name', async () => {
  render(<ReportModal {...defaultProps} />, { useRedux: true });
  const reportNameTextbox = screen.getByTestId('report-name-test');
  const addButton = screen.getByRole('button', { name: /add/i });

  expect(reportNameTextbox).toHaveDisplayValue('Weekly Report');
  expect(addButton).toBeEnabled();

  await userEvent.clear(reportNameTextbox);

  expect(reportNameTextbox).toHaveDisplayValue('');
  expect(addButton).toBeDisabled();
});

test('shows xlsx notification format option', () => {
  render(<ReportModal {...defaultProps} />, { useRedux: true });
  expect(
    screen.getByText('Formatted Excel attached in email'),
  ).toBeInTheDocument();
});

test('creates a new email report via modal Add button', async () => {
  // The modal calls POST /api/v1/report/subscribe; creation_method, editors, and
  // recipients are derived server-side — the client payload intentionally omits them.
  fetchMock.post(
    'glob:*/api/v1/report/subscribe',
    { id: 1, result: {} },
    { name: 'post-subscribe' },
  );

  render(<ReportModal {...defaultProps} />, { useRedux: true });

  const addButton = screen.getByRole('button', { name: /add/i });
  await userEvent.click(addButton);

  // Verify exactly one POST to the subscribe endpoint
  await waitFor(() => {
    const postCalls = fetchMock.callHistory.calls('post-subscribe');
    expect(postCalls).toHaveLength(1);
  });

  const postCalls = fetchMock.callHistory.calls('post-subscribe');
  const body = JSON.parse(postCalls[0].options.body as string);
  expect(body.name).toBe('Weekly Report');
  expect(body.type).toBe('Report');
  expect(body.crontab).toBeDefined();
  // creation_method, editors, and recipients are set server-side; not in the client payload
  expect(body.creation_method).toBeUndefined();
  expect(body.recipients).toBeUndefined();
  expect(body.dashboard).toBe(1);
  expect(body.chart).toBeUndefined();
});

test('creating a chart report in a dashboard context sends only the chart id', async () => {
  // Explore opened from a dashboard passes a dashboardId alongside the chart;
  // a payload carrying both ids is rejected by the API with a 422.
  fetchMock.post(
    'glob:*/api/v1/report/subscribe',
    { id: 1, result: {} },
    { name: 'post-subscribe-chart' },
  );

  const chartFromDashboardProps = {
    ...defaultProps,
    dashboardId: 7,
    chart: { id: 119, sliceFormData: { viz_type: VizType.Line } },
    creationMethod: 'charts' as const,
  };
  render(<ReportModal {...chartFromDashboardProps} />, { useRedux: true });

  const addButton = screen.getByRole('button', { name: /add/i });
  await userEvent.click(addButton);

  await waitFor(() => {
    const postCalls = fetchMock.callHistory.calls('post-subscribe-chart');
    expect(postCalls).toHaveLength(1);
  });

  const postCalls = fetchMock.callHistory.calls('post-subscribe-chart');
  const body = JSON.parse(postCalls[0].options.body as string);
  expect(body.chart).toBe(119);
  expect(body.dashboard).toBeUndefined();
});

test('text-based chart hides screenshot width and shows message content', () => {
  // Table is text-based: should show message content but hide custom width
  const textChartProps = {
    ...defaultProps,
    dashboardId: undefined,
    chart: { id: 1, sliceFormData: { viz_type: VizType.Table } },
    chartName: 'My Table Chart',
    creationMethod: 'charts' as const,
  };
  render(<ReportModal {...textChartProps} />, { useRedux: true });

  // Message content section should be visible
  expect(screen.getByText('Message content')).toBeInTheDocument();
  expect(screen.getByText(/Text embedded in email/i)).toBeInTheDocument();

  // Screenshot width should NOT be visible for text-based chart
  expect(screen.queryByText('Screenshot width')).not.toBeInTheDocument();
});

test('non-text chart shows screenshot width and message content', () => {
  const lineChartProps = {
    ...defaultProps,
    dashboardId: undefined,
    chart: { id: 1, sliceFormData: { viz_type: VizType.Line } },
    chartName: 'My Line Chart',
    creationMethod: 'charts' as const,
  };
  render(<ReportModal {...lineChartProps} />, { useRedux: true });

  // Both message content and screenshot width should be visible
  expect(screen.getByText('Message content')).toBeInTheDocument();
  expect(screen.getByText('Screenshot width')).toBeInTheDocument();
});

test('screenshot width input preserves a typed zero instead of dropping it', async () => {
  const lineChartProps = {
    ...defaultProps,
    dashboardId: undefined,
    chart: { id: 1, sliceFormData: { viz_type: VizType.Line } },
    chartName: 'My Line Chart',
    creationMethod: 'charts' as const,
  };
  render(<ReportModal {...lineChartProps} />, { useRedux: true });

  const widthInput = screen.getByPlaceholderText(
    'Input custom width in pixels',
  );

  // The old `|| null` / `|| ''` logic silently coerced a typed 0 to null, so the
  // invalid width was swallowed instead of being submitted and surfaced by the
  // server's min-width validation. The field must preserve the literal value.
  await userEvent.type(widthInput, '0');
  expect(widthInput).toHaveDisplayValue('0');

  // Clearing the field still yields an empty value (parsed NaN → null).
  await userEvent.clear(widthInput);
  expect(widthInput).toHaveDisplayValue('');
});

test('dashboard report hides message content section', () => {
  const dashboardProps = {
    ...defaultProps,
    chart: undefined,
    dashboardName: 'My Dashboard',
  };
  render(<ReportModal {...dashboardProps} />, { useRedux: true });

  // Message content (radio group) should NOT be visible for dashboard
  expect(screen.queryByText('Message content')).not.toBeInTheDocument();
  // Screenshot width SHOULD be visible
  expect(screen.getByText('Screenshot width')).toBeInTheDocument();
});

test('renders edit mode when report exists in store', () => {
  const existingReport = {
    id: 42,
    name: 'Existing Dashboard Report',
    description: 'An existing report',
    crontab: '0 9 * * 1',
    creation_method: 'dashboards',
    report_format: 'PNG',
    timezone: 'America/New_York',
    active: true,
    type: 'Report',
    dashboard: 1,
    editors: [1],
    recipients: [
      {
        recipient_config_json: { target: 'test@test.com' },
        type: 'Email',
      },
    ],
  };
  const store = createStore(
    {
      reports: {
        dashboards: { 1: existingReport },
      },
    },
    reducerIndex,
  );

  render(<ReportModal {...defaultProps} />, { useRedux: true, store });

  // Edit mode title
  expect(screen.getByText('Edit email report')).toBeInTheDocument();
  // Report name populated from store
  expect(screen.getByTestId('report-name-test')).toHaveDisplayValue(
    'Existing Dashboard Report',
  );
  // Save button instead of Add
  expect(screen.getByRole('button', { name: /save/i })).toBeInTheDocument();
});

test('edit mode in a dashboard context resolves and saves the chart report', async () => {
  // With both schedules in the store, the modal must load the chart's own
  // report, not the dashboard's, and PUT to its id with only the chart set.
  const dashboardReport = {
    id: 42,
    name: 'Existing Dashboard Report',
    creation_method: 'dashboards',
    crontab: '0 12 * * 1',
    dashboard_id: 7,
    chart_id: null,
    report_format: 'PNG',
    active: true,
    type: 'Report',
    timezone: 'America/New_York',
  };
  const chartReport = {
    ...dashboardReport,
    id: 77,
    name: 'Existing Chart Report',
    creation_method: 'charts',
    dashboard_id: null,
    chart_id: 119,
  };
  const store = createStore(
    {
      reports: {
        dashboards: { 7: dashboardReport },
        charts: { 119: chartReport },
      },
    },
    reducerIndex,
  );

  fetchMock.put(
    'glob:*/api/v1/report/77',
    { id: 77, result: {} },
    { name: 'put-report-77' },
  );

  const chartFromDashboardProps = {
    ...defaultProps,
    dashboardId: 7,
    chart: { id: 119, sliceFormData: { viz_type: VizType.Line } },
    creationMethod: 'charts' as const,
  };
  render(<ReportModal {...chartFromDashboardProps} />, {
    useRedux: true,
    store,
  });

  expect(screen.getByTestId('report-name-test')).toHaveDisplayValue(
    'Existing Chart Report',
  );

  const saveButton = screen.getByRole('button', { name: /save/i });
  await userEvent.click(saveButton);

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('put-report-77');
    expect(calls.length).toBeGreaterThan(0);
  });

  const calls = fetchMock.callHistory.calls('put-report-77');
  const body = JSON.parse(calls[calls.length - 1].options.body as string);
  expect(body.chart).toBe(119);
  expect(body.dashboard).toBeUndefined();
});

test('edit mode dispatches editReport via PUT on save', async () => {
  const existingReport = {
    id: 42,
    name: 'Existing Report',
    description: '',
    crontab: '0 12 * * 1',
    creation_method: 'dashboards',
    report_format: 'PNG',
    timezone: 'America/New_York',
    active: true,
    type: 'Report',
    dashboard: 1,
    editors: [1],
    recipients: [
      {
        recipient_config_json: { target: 'test@test.com' },
        type: 'Email',
      },
    ],
  };
  const store = createStore(
    {
      reports: {
        dashboards: { 1: existingReport },
      },
    },
    reducerIndex,
  );

  fetchMock.put(
    'glob:*/api/v1/report/42',
    { id: 42, result: {} },
    {
      name: 'put-report-42',
    },
  );

  render(<ReportModal {...defaultProps} />, { useRedux: true, store });

  expect(screen.getByText('Edit email report')).toBeInTheDocument();
  const saveButton = screen.getByRole('button', { name: /save/i });
  await userEvent.click(saveButton);

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('put-report-42');
    expect(calls.length).toBeGreaterThan(0);
  });

  const calls = fetchMock.callHistory.calls('put-report-42');
  const body = JSON.parse(calls[calls.length - 1].options.body as string);

  // Pin critical payload fields to catch regressions
  expect(body.type).toBe('Report');
  expect(body.name).toBe('Existing Report');
  expect(body.crontab).toBe('0 12 * * 1');
  expect(body.report_format).toBe('PNG');
  expect(body.dashboard).toBe(1);
  expect(body.editors).toEqual([99]);
  expect(body.recipients).toBeDefined();
  expect(body.recipients[0].type).toBe('Email');
});

test('editing a paused report keeps it paused', async () => {
  const existingReport = {
    id: 42,
    name: 'Paused Report',
    description: 'Old description',
    crontab: '0 12 * * 1',
    creation_method: 'dashboards',
    report_format: 'PNG',
    timezone: 'America/New_York',
    active: false,
    type: 'Report',
    dashboard: 1,
    editors: [1],
    recipients: [
      {
        recipient_config_json: { target: 'test@test.com' },
        type: 'Email',
      },
    ],
  };
  const store = createStore(
    {
      reports: {
        dashboards: { 1: existingReport },
      },
    },
    reducerIndex,
  );

  fetchMock.put(
    'glob:*/api/v1/report/42',
    {
      id: 42,
      result: {
        type: 'Report',
        dashboard: 1,
        creation_method: 'dashboards',
        name: 'Paused Report',
        description: 'Updated description',
        active: false,
      },
    },
    { name: 'put-report-42' },
  );

  render(<ReportModal {...defaultProps} />, { useRedux: true, store });

  const descriptionInput = screen.getByTestId('report-description-test');
  await userEvent.clear(descriptionInput);
  await userEvent.type(descriptionInput, 'Updated description');
  await userEvent.click(screen.getByRole('button', { name: /save/i }));

  await waitFor(() => {
    const state = store.getState() as unknown as { reports: ReportsState };
    expect(state.reports.dashboards?.[1]?.description).toBe(
      'Updated description',
    );
  });

  const body = JSON.parse(
    fetchMock.callHistory.calls('put-report-42')[0].options.body as string,
  );
  expect(body.description).toBe('Updated description');
  expect(body.active).toBe(false);
  const state = store.getState() as unknown as { reports: ReportsState };
  expect(state.reports.dashboards?.[1]?.active).toBe(false);
});

test('edit mode preserves the fetched report_format on save', async () => {
  // XLSX is never the visualization default, so this fails if the stored
  // format is dropped and the save falls back to defaultNotificationFormat.
  const fetchedReport = {
    active: true,
    chart_id: 96,
    creation_method: 'charts',
    crontab: '0 12 * * 1',
    dashboard_id: null,
    description: '',
    id: 44,
    name: 'Existing XLSX Report',
    report_format: 'XLSX',
    timezone: 'America/New_York',
    type: 'Report',
  };
  const store = createStore(
    {
      reports: {
        charts: { 96: fetchedReport },
      },
    },
    reducerIndex,
  );

  fetchMock.put(
    'glob:*/api/v1/report/44',
    { id: 44, result: {} },
    {
      name: 'put-report-44',
    },
  );

  const chartProps = {
    ...defaultProps,
    dashboardId: undefined,
    chart: { id: 96, sliceFormData: { viz_type: VizType.Line } },
    creationMethod: 'charts' as const,
  };
  render(<ReportModal {...chartProps} />, { useRedux: true, store });

  expect(screen.getByText('Edit email report')).toBeInTheDocument();
  expect(
    screen.getByRole('radio', { name: 'Formatted Excel attached in email' }),
  ).toBeChecked();

  const saveButton = screen.getByRole('button', { name: /save/i });
  await userEvent.click(saveButton);

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('put-report-44');
    expect(calls.length).toBeGreaterThan(0);
  });

  const calls = fetchMock.callHistory.calls('put-report-44');
  const body = JSON.parse(calls[calls.length - 1].options.body as string);
  expect(body.report_format).toBe('XLSX');
});

test('changing a legacy chart subscription format requires an explicit takeover', async () => {
  mockedIsFeatureEnabled.mockImplementation(
    featureFlag =>
      featureFlag === FeatureFlag.AlertReports ||
      featureFlag === FeatureFlag.AlertReportDynamicExecutor,
  );
  mockedGetBootstrapData.mockReturnValue({
    ...bootstrapData(),
    user: {
      firstName: 'Chart',
      lastName: 'Subscriber',
      username: 'subscriber',
      isActive: true,
      isAnonymous: false,
      userId: 7,
      roles: {},
      permissions: {},
      groups: [],
    },
  });
  const existingReport = {
    id: 44,
    chart_id: 96,
    creation_method: 'charts',
    crontab: '0 12 * * 1',
    name: 'Existing Chart Report',
    report_format: 'PNG',
    run_as_type: null,
    run_as: null,
  };
  const store = createStore(
    { reports: { charts: { 96: existingReport } } },
    reducerIndex,
  );
  fetchMock.put(
    'glob:*/api/v1/report/44',
    { id: 44, result: {} },
    {
      name: 'put-chart-format',
    },
  );
  render(
    <ReportModal
      {...defaultProps}
      dashboardId={undefined}
      chart={{ id: 96, sliceFormData: { viz_type: VizType.Line } }}
      creationMethod="charts"
    />,
    { useRedux: true, store },
  );

  const save = screen.getByRole('button', { name: 'Save' });
  expect(save).toBeEnabled();
  await userEvent.click(
    screen.getByRole('radio', { name: 'Formatted CSV attached in email' }),
  );
  expect(save).toBeDisabled();
  await userEvent.click(
    screen.getByRole('button', { name: 'Execute using my permissions' }),
  );
  expect(save).toBeEnabled();
  await userEvent.click(save);

  await waitFor(() => {
    expect(fetchMock.callHistory.calls('put-chart-format')).toHaveLength(1);
  });
  const body = JSON.parse(
    fetchMock.callHistory.calls('put-chart-format')[0].options.body as string,
  );
  expect(body.report_format).toBe('CSV');
  expect(body.run_as).toBe(7);
  expect(body.run_as_type).toBe('fixed_user');
});

test('unchanged chart subscription format needs no takeover', async () => {
  mockedIsFeatureEnabled.mockImplementation(
    featureFlag =>
      featureFlag === FeatureFlag.AlertReports ||
      featureFlag === FeatureFlag.AlertReportDynamicExecutor,
  );
  const store = createStore(
    {
      reports: {
        charts: {
          96: {
            id: 44,
            chart_id: 96,
            creation_method: 'charts',
            crontab: '0 12 * * 1',
            name: 'Existing Chart Report',
            report_format: 'PNG',
            run_as_type: null,
            run_as: null,
          },
        },
      },
    },
    reducerIndex,
  );
  fetchMock.put(
    'glob:*/api/v1/report/44',
    { id: 44, result: {} },
    {
      name: 'put-chart-metadata',
    },
  );
  render(
    <ReportModal
      {...defaultProps}
      dashboardId={undefined}
      chart={{ id: 96, sliceFormData: { viz_type: VizType.Line } }}
      creationMethod="charts"
    />,
    { useRedux: true, store },
  );

  expect(
    screen.queryByRole('button', { name: 'Execute using my permissions' }),
  ).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => {
    expect(fetchMock.callHistory.calls('put-chart-metadata')).toHaveLength(1);
  });
  const body = JSON.parse(
    fetchMock.callHistory.calls('put-chart-metadata')[0].options.body as string,
  );
  expect(body.run_as).toBeUndefined();
  expect(body.run_as_type).toBeUndefined();
});

test('changing a chart subscription format needs no takeover when it runs as the owner', async () => {
  mockedIsFeatureEnabled.mockImplementation(
    featureFlag =>
      featureFlag === FeatureFlag.AlertReports ||
      featureFlag === FeatureFlag.AlertReportDynamicExecutor,
  );
  mockedGetBootstrapData.mockReturnValue({
    ...bootstrapData(),
    user: {
      firstName: 'Chart',
      lastName: 'Subscriber',
      username: 'subscriber',
      isActive: true,
      isAnonymous: false,
      userId: 7,
      roles: {},
      permissions: {},
      groups: [],
    },
  });
  const store = createStore(
    {
      reports: {
        charts: {
          96: {
            id: 44,
            chart_id: 96,
            creation_method: 'charts',
            crontab: '0 12 * * 1',
            name: 'Existing Chart Report',
            report_format: 'PNG',
            run_as_type: 'fixed_user',
            run_as: { id: 7 },
          },
        },
      },
    },
    reducerIndex,
  );
  fetchMock.put(
    'glob:*/api/v1/report/44',
    { id: 44, result: {} },
    {
      name: 'put-chart-self',
    },
  );
  render(
    <ReportModal
      {...defaultProps}
      dashboardId={undefined}
      chart={{ id: 96, sliceFormData: { viz_type: VizType.Line } }}
      creationMethod="charts"
    />,
    { useRedux: true, store },
  );

  await userEvent.click(
    screen.getByRole('radio', { name: 'Formatted CSV attached in email' }),
  );
  expect(
    screen.queryByRole('button', { name: 'Execute using my permissions' }),
  ).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => {
    expect(fetchMock.callHistory.calls('put-chart-self')).toHaveLength(1);
  });
  const body = JSON.parse(
    fetchMock.callHistory.calls('put-chart-self')[0].options.body as string,
  );
  expect(body.report_format).toBe('CSV');
  expect(body.run_as).toBeUndefined();
});

test('new subscription refreshes its server-defaulted executor before format edits', async () => {
  mockedIsFeatureEnabled.mockImplementation(
    featureFlag =>
      featureFlag === FeatureFlag.AlertReports ||
      featureFlag === FeatureFlag.AlertReportDynamicExecutor,
  );
  mockedGetBootstrapData.mockReturnValue({
    ...bootstrapData(),
    user: {
      firstName: 'Chart',
      lastName: 'Subscriber',
      username: 'subscriber',
      isActive: true,
      isAnonymous: false,
      userId: 7,
      roles: {},
      permissions: {},
      groups: [],
    },
  });
  fetchMock.post(
    'glob:*/api/v1/report/subscribe',
    {
      id: 44,
      result: { chart: 96, creation_method: 'charts', report_format: 'PNG' },
    },
    { name: 'post-chart-subscribe' },
  );
  fetchMock.modifyRoute('report-list', {
    response: {
      result: [
        {
          id: 44,
          chart_id: 96,
          creation_method: 'charts',
          name: 'Weekly Report',
          report_format: 'PNG',
          run_as_type: 'fixed_user',
          run_as: { id: 7 },
        },
      ],
    },
  });
  const store = createStore({}, reducerIndex);
  render(
    <ReportModal
      {...defaultProps}
      dashboardId={undefined}
      chart={{ id: 96, sliceFormData: { viz_type: VizType.Line } }}
      creationMethod="charts"
    />,
    { useRedux: true, store },
  );

  await userEvent.click(screen.getByRole('button', { name: 'Add' }));
  await waitFor(() => {
    const state = store.getState() as unknown as { reports: ReportsState };
    expect(state.reports.charts?.[96].run_as).toEqual({ id: 7 });
  });
  await userEvent.click(
    screen.getByRole('radio', { name: 'Formatted CSV attached in email' }),
  );
  expect(
    screen.queryByRole('button', { name: 'Execute using my permissions' }),
  ).not.toBeInTheDocument();
});

test('edit mode does not fall back to user id when subject id is unavailable', async () => {
  mockedGetBootstrapData.mockReturnValue(
    bootstrapData({
      user_subject_id: undefined,
      user_subjects: [],
    }),
  );

  const existingReport = {
    id: 43,
    name: 'Existing Report',
    description: '',
    crontab: '0 12 * * 1',
    creation_method: 'dashboards',
    report_format: 'PNG',
    timezone: 'America/New_York',
    active: true,
    type: 'Report',
    dashboard: 1,
    editors: [99],
    recipients: [
      {
        recipient_config_json: { target: 'test@test.com' },
        type: 'Email',
      },
    ],
  };
  const store = createStore(
    {
      reports: {
        dashboards: { 1: existingReport },
      },
    },
    reducerIndex,
  );

  fetchMock.put(
    'glob:*/api/v1/report/43',
    { id: 43, result: {} },
    {
      name: 'put-report-43',
    },
  );

  render(<ReportModal {...defaultProps} />, {
    useRedux: true,
    store,
  });

  const saveButton = screen.getByRole('button', { name: /save/i });
  await userEvent.click(saveButton);

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('put-report-43');
    expect(calls.length).toBeGreaterThan(0);
  });

  const calls = fetchMock.callHistory.calls('put-report-43');
  const body = JSON.parse(calls[calls.length - 1].options.body as string);

  expect(body.editors).toBeUndefined();
});

test('submit failure dispatches danger toast and keeps modal open', async () => {
  fetchMock.post(REPORT_ENDPOINT, 500, { name: 'post-fail' });
  const onHide = jest.fn();

  const store = createStore({}, reducerIndex);
  render(<ReportModal {...defaultProps} onHide={onHide} />, {
    useRedux: true,
    store,
  });

  const addButton = screen.getByRole('button', { name: /add/i });
  await userEvent.click(addButton);

  // The addReport action catches 500 errors, dispatches a danger toast, and re-throws
  await waitFor(() => {
    const toasts = (store.getState() as any).messageToasts;
    expect(toasts.length).toBeGreaterThan(0);
    expect(
      toasts.some((t: { text: string }) =>
        t.text.includes('Failed to create report'),
      ),
    ).toBe(true);
  });

  // Modal stays open; onHide should NOT have been called.
  expect(onHide).not.toHaveBeenCalled();
  expect(screen.getByText('Schedule a new email report')).toBeInTheDocument();
});

const subscriberBootstrapData = (): BootstrapData => ({
  ...bootstrapData(),
  user: {
    firstName: 'Dashboard',
    lastName: 'Subscriber',
    username: 'subscriber',
    isActive: true,
    isAnonymous: false,
    userId: 7,
    roles: {},
    permissions: {},
    groups: [],
  },
});

test('duplicate subscription opens the existing report for editing', async () => {
  mockedGetBootstrapData.mockReturnValue(subscriberBootstrapData());
  fetchMock.post(
    'glob:*/api/v1/report/subscribe',
    {
      status: 409,
      body: {
        errors: [{ message: 'Resource already has an attached report.' }],
      },
    },
    { name: 'post-duplicate-subscribe' },
  );
  fetchMock.modifyRoute('report-list', {
    response: {
      result: [
        {
          id: 12,
          dashboard_id: 1,
          creation_method: 'dashboards',
          name: 'My existing report',
          crontab: '0 9 * * *',
          report_format: 'PNG',
        },
      ],
    },
  });
  const onHide = jest.fn();
  const store = createStore({}, reducerIndex);
  render(<ReportModal {...defaultProps} chart={undefined} onHide={onHide} />, {
    useRedux: true,
    store,
  });

  // A width typed into the abandoned create form must not carry over onto
  // the existing report, since the list endpoint does not return custom_width.
  await userEvent.type(
    screen.getByPlaceholderText('Input custom width in pixels'),
    '1200',
  );
  await userEvent.click(screen.getByRole('button', { name: 'Add' }));

  expect(await screen.findByText('Edit email report')).toBeInTheDocument();
  expect(screen.getByTestId('report-name-test')).toHaveDisplayValue(
    'My existing report',
  );
  expect(
    screen.getByPlaceholderText('Input custom width in pixels'),
  ).toHaveDisplayValue('');
  const toasts = (store.getState() as any).messageToasts;
  expect(
    toasts.some((toast: { text: string }) =>
      toast.text.includes('already subscribed to this dashboard'),
    ),
  ).toBe(true);
  expect(
    toasts.some((toast: { text: string }) =>
      toast.text.includes('Failed to create report'),
    ),
  ).toBe(false);
  expect(screen.queryByText('Failed to create report')).not.toBeInTheDocument();
  expect(onHide).not.toHaveBeenCalled();

  fetchMock.modifyRoute('report-list', { response: {} });
  fetchMock.removeRoute('post-duplicate-subscribe');
});

test('duplicate chart subscription opens the existing chart report for editing', async () => {
  mockedGetBootstrapData.mockReturnValue(subscriberBootstrapData());
  fetchMock.post(
    'glob:*/api/v1/report/subscribe',
    {
      status: 409,
      body: {
        errors: [{ message: 'Resource already has an attached report.' }],
      },
    },
    { name: 'post-duplicate-chart-subscribe' },
  );
  fetchMock.modifyRoute('report-list', {
    response: {
      result: [
        {
          id: 13,
          chart_id: 1,
          creation_method: 'charts',
          name: 'My existing chart report',
          crontab: '0 9 * * *',
          report_format: 'PNG',
        },
      ],
    },
  });
  const chartProps = {
    ...defaultProps,
    dashboardId: undefined,
    chart: { id: 1, sliceFormData: { viz_type: VizType.Line } },
    chartName: 'My Line Chart',
    creationMethod: 'charts' as const,
  };
  const store = createStore({}, reducerIndex);
  render(<ReportModal {...chartProps} />, { useRedux: true, store });

  await userEvent.click(screen.getByRole('button', { name: 'Add' }));

  expect(await screen.findByText('Edit email report')).toBeInTheDocument();
  expect(screen.getByTestId('report-name-test')).toHaveDisplayValue(
    'My existing chart report',
  );
  const toasts = (store.getState() as any).messageToasts;
  expect(
    toasts.some((toast: { text: string }) =>
      toast.text.includes('already subscribed to this chart'),
    ),
  ).toBe(true);

  fetchMock.modifyRoute('report-list', { response: {} });
  fetchMock.removeRoute('post-duplicate-chart-subscribe');
});

test('duplicate subscription shows the error when the existing report cannot be found', async () => {
  mockedGetBootstrapData.mockReturnValue(subscriberBootstrapData());
  fetchMock.post(
    'glob:*/api/v1/report/subscribe',
    {
      status: 409,
      body: {
        errors: [{ message: 'Resource already has an attached report.' }],
      },
    },
    { name: 'post-duplicate-subscribe-missing' },
  );
  const store = createStore({}, reducerIndex);
  render(<ReportModal {...defaultProps} />, { useRedux: true, store });

  await userEvent.click(screen.getByRole('button', { name: 'Add' }));

  expect(
    await screen.findByText('Failed to create report'),
  ).toBeInTheDocument();
  expect(screen.getByText('Schedule a new email report')).toBeInTheDocument();

  fetchMock.removeRoute('post-duplicate-subscribe-missing');
});

// ---------------------------------------------------------------------------
// Error Handling section tests
// ---------------------------------------------------------------------------

const enableRetryFlag = () => {
  mockedIsFeatureEnabled.mockImplementation(
    (featureFlag: string) =>
      featureFlag === FeatureFlag.AlertReports ||
      featureFlag === FeatureFlag.AlertReportsRetry,
  );
};

test('Error Handling section is hidden when ALERT_REPORTS_RETRY flag is off', () => {
  const store = createStore({}, reducerIndex);
  render(<ReportModal {...defaultProps} />, { useRedux: true, store });

  expect(screen.queryByText('Error Handling')).not.toBeInTheDocument();
});

test('Error Handling section is visible when ALERT_REPORTS_RETRY flag is on', () => {
  enableRetryFlag();
  const store = createStore({}, reducerIndex);
  render(<ReportModal {...defaultProps} />, { useRedux: true, store });

  expect(screen.getByText('Error Handling')).toBeInTheDocument();
  const enableRetriesCheckbox = screen.getByRole('checkbox', {
    name: /enable retries/i,
  });
  expect(enableRetriesCheckbox).not.toBeChecked();
});

test('conditional retry fields are hidden when Enable Retries is unchecked', () => {
  enableRetryFlag();
  const store = createStore({}, reducerIndex);
  render(<ReportModal {...defaultProps} />, { useRedux: true, store });

  expect(screen.queryByText('Maximum Retry Attempts')).not.toBeInTheDocument();
  expect(screen.queryByText('Send Failed Reports')).not.toBeInTheDocument();
  expect(screen.queryByText('Failure Notifications')).not.toBeInTheDocument();
});

test('conditional retry fields appear when Enable Retries is checked', async () => {
  enableRetryFlag();
  const store = createStore({}, reducerIndex);
  render(<ReportModal {...defaultProps} />, { useRedux: true, store });

  const enableRetriesCheckbox = screen.getByRole('checkbox', {
    name: /enable retries/i,
  });
  await userEvent.click(enableRetriesCheckbox);

  await waitFor(() => {
    expect(screen.getByText('Maximum Retry Attempts')).toBeInTheDocument();
    expect(screen.getByText('Send Failed Reports')).toBeInTheDocument();
    expect(screen.getByText('Failure Notifications')).toBeInTheDocument();
  });
});

test('retry fields are included in the POST body when Enable Retries is enabled', async () => {
  enableRetryFlag();
  fetchMock.post(REPORT_ENDPOINT, { result: {} }, { name: 'post-retry' });
  const store = createStore({}, reducerIndex);
  render(
    <ReportModal
      {...defaultProps}
      dashboardId={undefined}
      chart={{ sliceFormData: { viz_type: 'bar' } } as any}
      creationMethod="charts"
    />,
    { useRedux: true, store },
  );

  // Enable retries
  const enableRetriesCheckbox = screen.getByRole('checkbox', {
    name: /enable retries/i,
  });
  await userEvent.click(enableRetriesCheckbox);

  // Submit
  const addButton = screen.getByRole('button', { name: /add/i });
  await userEvent.click(addButton);

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('post-retry');
    const lastCall = calls[calls.length - 1];
    const body = JSON.parse(lastCall.options.body as string);
    expect(body.retry_on_failure).toBe(true);
    expect(typeof body.retry_max_attempts).toBe('number');
    expect(typeof body.send_failed_reports).toBe('boolean');
    expect(typeof body.retry_notify_owners).toBe('boolean');
    expect(typeof body.retry_notify_recipients).toBe('boolean');
  });
});

test.each([false, true])(
  'dashboard header notice follows published=%s',
  async published => {
    fetchMock.get(
      '/api/v1/dashboard/1',
      { result: { published } },
      { name: 'notice-dashboard' },
    );
    render(<ReportModal {...defaultProps} />, { useRedux: true });
    await waitFor(() =>
      expect(fetchMock.callHistory.called('notice-dashboard')).toBe(true),
    );
    await fetchMock.callHistory.flush(true);
    if (published) {
      expect(
        screen.queryByText('Draft dashboard access'),
      ).not.toBeInTheDocument();
    } else {
      // Not toBeVisible: the antd Modal's zoom-appear class keeps opacity 0
      // until rc-motion's rAF steps run, which would time the open animation.
      expect(
        await screen.findByText('Draft dashboard access'),
      ).toBeInTheDocument();
    }
    fetchMock.removeRoute('notice-dashboard');
  },
);

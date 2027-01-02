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
import { isEqual } from 'lodash-es';
import {
  ErrorTypeEnum,
  FeatureFlag,
  isFeatureEnabled,
  type Level,
} from '@superset-ui/core';
import {
  act,
  render,
  screen,
  userEvent,
  waitFor,
  within,
  createStore,
  fireEvent,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import {
  CHECK_ROUTE,
  checkedRange,
  checkLimit,
  checkRequestOf,
  checkResult,
  spanFailure,
  spanLimits,
  unboundedFailure,
  type CheckAnswer,
  type CheckRequest,
} from 'spec/helpers/timeRangeCheck';
import { buildErrorTooltipMessage } from './buildErrorTooltipMessage';
import AlertReportModal, { AlertReportModalProps } from './AlertReportModal';
import * as navigationUtils from 'src/utils/navigationUtils';
import { AlertObject, NotificationMethodOption } from './types';
import { SubjectType } from 'src/types/Subject';
import {
  getErrorMessageComponentRegistry,
  TimeoutErrorMessage,
  OAuth2RedirectMessage,
} from 'src/components/ErrorMessage';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(() => true),
}));

const mockedIsFeatureEnabled = isFeatureEnabled as jest.MockedFunction<
  typeof isFeatureEnabled
>;

jest.mock('src/utils/getBootstrapData', () => ({
  __esModule: true,
  default: jest.fn(() => ({
    common: {
      conf: {},
      feature_flags: {},
      user_subject_id: 1,
      user_subjects: [1],
    },
  })),
}));

let mockNotificationMethods = ['Email', 'Slack', 'SlackV2'];

jest.mock('src/features/databases/state.ts', () => ({
  useCommonConf: () => ({
    ALERT_REPORTS_NOTIFICATION_METHODS: mockNotificationMethods,
  }),
}));

const mockGetChartDataRequest = jest.fn().mockResolvedValue({
  json: { result: [{ data: [] }] },
});
jest.mock('src/components/Chart/chartAction', () => ({
  ...jest.requireActual('src/components/Chart/chartAction'),
  getChartDataRequest: (...args: unknown[]) => mockGetChartDataRequest(...args),
}));

const mockEditorSubject = {
  id: 1,
  label: 'Superset Admin',
  type: SubjectType.User,
};

const generateMockPayload = (dashboard = true) => {
  const mockPayload = {
    active: false,
    context_markdown: 'string',
    creation_method: 'alerts_reports',
    crontab: '0 0 * * *',
    custom_width: null,
    database: {
      database_name: 'examples',
      id: 1,
      value: 1,
    },
    description: 'Some description',
    extra: {},
    force_screenshot: true,
    grace_period: 14400,
    id: 1,
    include_cta: true,
    last_eval_dttm: null,
    last_state: 'Not triggered',
    last_value: null,
    last_value_row_json: null,
    log_retention: 90,
    name: 'Test Alert',
    editors: [mockEditorSubject],
    recipients: [
      {
        id: 1,
        recipient_config_json: '{"target": "test@user.com"}',
        type: 'Email',
      },
    ],
    report_format: 'PNG',
    sql: 'Select * From DB',
    timezone: 'America/Rainy_River',
    type: 'Alert',
    validator_config_json: '{"threshold": 10.0, "op": "<"}',
    validator_type: 'operator',
    working_timeout: 3600,
  };
  if (dashboard) {
    return {
      ...mockPayload,
      dashboard: { id: 1, dashboard_title: 'Test Dashboard' },
    };
  }
  return {
    ...mockPayload,
    chart: {
      id: 1,
      slice_name: 'test chart',
      viz_type: 'table',
      value: 1,
    },
  };
};

// mocking resource endpoints
const FETCH_DASHBOARD_ENDPOINT = 'glob:*/api/v1/report/1';
const FETCH_CHART_ENDPOINT = 'glob:*/api/v1/report/2';
const FETCH_REPORT_WITH_FILTERS_ENDPOINT = 'glob:*/api/v1/report/3';
const FETCH_REPORT_NO_FILTER_NAME_ENDPOINT = 'glob:*/api/v1/report/4';
const FETCH_REPORT_OVERWRITE_ENDPOINT = 'glob:*/api/v1/report/5';

fetchMock.get(
  FETCH_DASHBOARD_ENDPOINT,
  { result: generateMockPayload(true) },
  { name: FETCH_DASHBOARD_ENDPOINT },
);
fetchMock.get(
  FETCH_CHART_ENDPOINT,
  { result: generateMockPayload(false) },
  { name: FETCH_CHART_ENDPOINT },
);
fetchMock.get(FETCH_REPORT_WITH_FILTERS_ENDPOINT, {
  result: {
    ...generateMockPayload(true),
    id: 3,
    type: 'Report',
    extra: {
      dashboard: {
        anchor: 'TAB_1',
        nativeFilters: [
          {
            nativeFilterId: 'NATIVE_FILTER-abc123',
            filterName: 'Country',
            filterType: 'filter_select',
            columnName: 'country',
            columnLabel: 'Country',
            filterValues: ['USA'],
          },
        ],
      },
    },
  },
});
fetchMock.get(FETCH_REPORT_NO_FILTER_NAME_ENDPOINT, {
  result: {
    ...generateMockPayload(true),
    id: 4,
    type: 'Report',
    extra: {
      dashboard: {
        nativeFilters: [
          {
            nativeFilterId: 'NATIVE_FILTER-xyz789',
            filterType: 'filter_select',
            columnName: 'region',
            columnLabel: 'Region',
            filterValues: ['West'],
          },
        ],
      },
    },
  },
});
fetchMock.get(FETCH_REPORT_OVERWRITE_ENDPOINT, {
  result: {
    ...generateMockPayload(true),
    id: 5,
    type: 'Report',
    extra: {
      dashboard: {
        nativeFilters: [
          {
            nativeFilterId: 'NATIVE_FILTER-abc123',
            filterName: 'Country',
            filterType: 'filter_select',
            columnName: 'country',
            columnLabel: 'Country',
            filterValues: ['USA'],
          },
        ],
      },
    },
  },
});

const FETCH_REPORT_INVALID_ANCHOR_ENDPOINT = 'glob:*/api/v1/report/7';
fetchMock.get(FETCH_REPORT_INVALID_ANCHOR_ENDPOINT, {
  result: {
    ...generateMockPayload(true),
    id: 7,
    type: 'Report',
    extra: {
      dashboard: {
        anchor: 'TAB_999',
        nativeFilters: [],
      },
    },
  },
});

// Related mocks
const editorsEndpoint = 'glob:*/api/v1/report/related/editors?*';
const databaseEndpoint = 'glob:*/api/v1/alert/related/database?*';
const dashboardEndpoint = 'glob:*/api/v1/alert/related/dashboard?*';
const chartEndpoint = 'glob:*/api/v1/alert/related/chart?*';
const reportUsersEndpoint = 'glob:*/api/v1/report/related/created_by?*';
const reportDashboardEndpoint = 'glob:*/api/v1/report/related/dashboard?*';
const reportChartEndpoint = 'glob:*/api/v1/report/related/chart?*';
const tabsEndpoint = 'glob:*/api/v1/dashboard/1/tabs';

const span = (days: number | null) => ({
  max_span: days === null ? null : { quantity: days, time_grain: 'P1D' },
  max_look_back: null,
  max_look_forward: null,
});
const dashboardLimits = (
  datasets: { id: number; days: number }[] = [],
  global: number | null = 365,
) => ({
  result: {
    global: span(global),
    dashboard: span(null),
    datasets: datasets.map(({ id, days }) => ({
      id,
      name: `dataset ${id}`,
      policy: span(days),
    })),
    timezone: 'UTC',
    needs_review: [],
    eligible_time_grains: [],
  },
});
const dashboardOneEndpoint = 'glob:*/api/v1/dashboard/1';
fetchMock.get(
  dashboardOneEndpoint,
  { result: { published: false } },
  { name: dashboardOneEndpoint },
);
fetchMock.get(editorsEndpoint, { result: [] });
fetchMock.get(databaseEndpoint, { result: [] });
// Named so tests can removeRoute() + re-register an override (an unnamed route
// cannot be removed by its matcher string, so the override would be ignored).
fetchMock.get(dashboardEndpoint, { result: [] }, { name: dashboardEndpoint });
fetchMock.get(chartEndpoint, { result: [{ text: 'table chart', value: 1 }] });
fetchMock.get(reportUsersEndpoint, { count: 0, result: [] });
// Named for the same reason as dashboardEndpoint above.
fetchMock.get(
  reportDashboardEndpoint,
  { result: [] },
  { name: reportDashboardEndpoint },
);
fetchMock.get(reportChartEndpoint, {
  result: [{ text: 'table chart', value: 1 }],
});
fetchMock.get(
  tabsEndpoint,
  {
    result: {
      all_tabs: {},
      tab_tree: [],
    },
  },
  { name: tabsEndpoint },
);

// Global Alerts & Reports configuration (SIP-209) and "Run As" user pickers.
const configurationEndpoint = 'glob:*/api/v1/report/configuration/';
const runAsEndpoint = 'glob:*/api/v1/report/related/run_as?*';
const runAlertQueryAsEndpoint =
  'glob:*/api/v1/report/related/run_alert_query_as?*';
const mockReportConfiguration = {
  alerts_attach_reports: true,
  alert_minimum_interval: 0,
  report_minimum_interval: 0,
  limit_recipients_to_users: false,
  allowed_email_domains: [],
};
fetchMock.get(
  configurationEndpoint,
  { result: mockReportConfiguration },
  { name: configurationEndpoint },
);
const runAsUsers = {
  count: 2,
  result: [
    { value: 1, text: 'Superset Admin', extra: { email: 'admin@example.com' } },
    { value: 2, text: 'Gamma User', extra: { email: 'gamma@example.com' } },
  ],
};
fetchMock.get(runAsEndpoint, runAsUsers, { name: runAsEndpoint });
fetchMock.get(runAlertQueryAsEndpoint, runAsUsers, {
  name: runAlertQueryAsEndpoint,
});

// Chart detail endpoint — called by getChartVisualizationType when a chart is selected
fetchMock.get('glob:*/api/v1/chart/*', {
  result: { viz_type: 'table' },
});

// Restore the default tabs route and remove any test-specific overrides.
// Called in afterEach so cleanup runs even when a test fails mid-way.
const restoreDefaultTabsRoute = () => {
  for (const name of [
    'clear-icon-tabs',
    'clear-icon-chart-data',
    'deferred-tabs',
    'overwrite-chart-data',
  ]) {
    try {
      fetchMock.removeRoute(name);
    } catch {
      // route may not exist if the test that adds it didn't run
    }
  }
  // Re-add the default empty tabs route if it was replaced
  try {
    fetchMock.removeRoute(tabsEndpoint);
  } catch {
    // already removed
  }
  fetchMock.get(
    tabsEndpoint,
    { result: { all_tabs: {}, tab_tree: [] } },
    { name: tabsEndpoint },
  );
};

afterEach(() => {
  mockNotificationMethods = ['Email', 'Slack', 'SlackV2'];
  restoreDefaultTabsRoute();

  // Clear call history so stale counts don't leak between tests
  fetchMock.clearHistory();

  // Remove test-specific named routes (try/catch — may not exist)
  for (const name of [
    'put-condition',
    'put-edit',
    'put-extra-dashboard',
    'create-post',
    'put-dashboard-payload',
    'put-report-1',
    'get-range-report',
    'put-range-report',
    'put-no-recipients',
    'put-all-tabs-nested',
    'put-single-top-level',
    'put-legacy-all-tabs',
    'put-partial-anchor',
    'get-legacy-all-tabs',
    'get-partial-anchor',
    'put-include-cta',
    'get-report-cta-false',
    'get-report-cta-absent',
    'tabs-99',
  ]) {
    try {
      fetchMock.removeRoute(name);
    } catch {
      // route may not exist
    }
  }

  // Reset chartData mock so stale resolved values don't leak
  mockGetChartDataRequest.mockReset();
  mockGetChartDataRequest.mockResolvedValue({
    json: { result: [{ data: [] }] },
  });
});

// Create a valid alert with all required fields entered for validation check

// @ts-expect-error will add id in factory function
const validAlert: AlertObject = {
  active: false,
  changed_on_delta_humanized: 'now',
  created_on: '2023-12-12T22:33:25.927764',
  creation_method: 'alerts_reports',
  crontab: '0 0 * * *',
  dashboard_id: 0,
  chart_id: 1,
  force_screenshot: false,
  include_cta: true,
  last_state: 'Not triggered',
  name: 'Test Alert',
  editors: [mockEditorSubject],
  recipients: [
    {
      type: NotificationMethodOption.Email,
      recipient_config_json: { target: 'test@user.com' },
    },
  ],
  timezone: 'America/Rainy_River',
  type: 'Alert',
  database: {
    id: 1,
    value: 1,
    database_name: 'test_db',
  } as any,
  sql: 'SELECT COUNT(*) FROM test_table',
  validator_config_json: {
    op: '>',
    threshold: 10.0,
  },
  working_timeout: 3600,
  chart: {
    id: 1,
    value: 1,
    label: 'Test Chart',
    slice_name: 'Test Chart',
    viz_type: 'table',
  } as any,
};

jest.mock('./buildErrorTooltipMessage', () => ({
  buildErrorTooltipMessage: jest.fn(),
}));

const generateMockedProps = (
  isReport = false,
  useValidAlert = false,
  useDashboard = true,
): AlertReportModalProps => {
  let alert;
  // switching ids for endpoint when testing dashboard vs chart edits
  if (useDashboard) {
    alert = { ...validAlert, id: 1 };
  } else {
    alert = { ...validAlert, id: 2 };
  }

  return {
    addDangerToast: () => {},
    addSuccessToast: () => {},
    onAdd: jest.fn(() => []),
    onHide: jest.fn(),
    alert: useValidAlert ? alert : null,
    show: true,
    isReport,
  };
};

// Matches the antd Select's rendered selection, whether it renders as
// content (single/tag mode) or as a selection item (default mode).
const selectedValueSelector = (title: string) =>
  `.ant-select-content-has-value[title="${title}"], .ant-select-selection-item[title="${title}"]`;

// combobox selector for mocking user input
const comboboxSelect = async (
  element: HTMLElement,
  value: string,
  newElementQuery: Function,
) => {
  expect(element).toBeInTheDocument();
  await userEvent.type(element, value);
  // userEvent's `{enter}` key sequence isn't reliably picked up by
  // rc-select's keydown handler under jsdom; dispatch the key event
  // directly, same as closeDropdown() does for Escape in Select.test.tsx.
  fireEvent.keyDown(element, { key: 'Enter', code: 'Enter', keyCode: 13 });
  await waitFor(() => {
    expect(newElementQuery()).toBeInTheDocument();
  });
};

const addAsyncSelectValue = async (
  selectName: RegExp,
  value: string,
  endpoint: string,
) => {
  const select = await screen.findByRole('combobox', { name: selectName });
  await userEvent.click(select);
  fireEvent.paste(select, {
    clipboardData: {
      getData: () => value,
    },
  });
  await waitFor(() => {
    expect(fetchMock.callHistory.calls(endpoint).length).toBeGreaterThan(0);
  });
};

const removeFirstAsyncSelectValue = async (testId: string) => {
  const select = await screen.findByTestId(testId);
  // eslint-disable-next-line testing-library/no-node-access
  const removeButton = select.querySelector(
    '.ant-select-selection-item-remove',
  );
  expect(removeButton).toBeInTheDocument();
  await userEvent.click(removeButton as HTMLElement);
};

// --------------- TEST SECTION ------------------
test('properly renders add alert text', () => {
  const addAlertProps = generateMockedProps();
  render(<AlertReportModal {...addAlertProps} />, { useRedux: true });
  // The title is now in the modal header, not as a heading role
  expect(screen.getByText('Add alert')).toBeInTheDocument();
  const addButton = screen.getByRole('button', { name: /add/i });
  expect(addButton).toBeInTheDocument();
});

test('properly renders edit alert text', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true)} />, {
    useRedux: true,
  });
  // The title is now in the modal header, not as a heading role
  expect(screen.getByText('Edit alert')).toBeInTheDocument();
  const saveButton = screen.getByRole('button', { name: /save/i });
  expect(saveButton).toBeInTheDocument();
});

test('properly renders add report text', () => {
  render(<AlertReportModal {...generateMockedProps(true)} />, {
    useRedux: true,
  });
  // The title is now in the modal header, not as a heading role
  expect(screen.getByText('Add report')).toBeInTheDocument();
  const addButton = screen.getByRole('button', { name: /add/i });
  expect(addButton).toBeInTheDocument();
});

test('properly renders edit report text', async () => {
  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  // The title is now in the modal header, not as a heading role
  expect(screen.getByText('Edit report')).toBeInTheDocument();
  const saveButton = screen.getByRole('button', { name: /save/i });
  expect(saveButton).toBeInTheDocument();
});

test('renders 5 sections for reports', () => {
  render(<AlertReportModal {...generateMockedProps(true)} />, {
    useRedux: true,
  });
  const sections = screen.getAllByRole('tab');
  expect(sections.length).toBe(5);
});

test('renders 6 sections for alerts', () => {
  render(<AlertReportModal {...generateMockedProps(false)} />, {
    useRedux: true,
  });

  const sections = screen.getAllByRole('tab');
  expect(sections.length).toBe(6);
});

// Validation
test('renders 5 checkmarks for a valid alert', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });

  // Wait for validation to complete by waiting for the modal to fully render
  await screen.findByText('Edit alert');

  const checkmarks = await screen.findAllByRole('img', {
    name: /check-circle/i,
  });
  expect(checkmarks.length).toEqual(5);
});

test('renders single checkmarks when creating a new alert', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  const checkmarks = await screen.findAllByRole('img', {
    name: /check-circle/i,
  });
  expect(checkmarks.length).toEqual(1);
});

test('disables save when validation fails', () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });

  expect(screen.getByRole('button', { name: /add/i })).toBeDisabled();
});

test('calls build tooltip', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  expect(buildErrorTooltipMessage).toHaveBeenCalled();
  expect(buildErrorTooltipMessage).toHaveBeenLastCalledWith({
    alertConditionSection: {
      errors: ['database', 'sql', 'alert condition'],
      name: 'Alert condition',
      hasErrors: true,
    },
    contentSection: {
      errors: ['content type'],
      name: 'Alert contents',
      hasErrors: true,
    },
    generalSection: {
      errors: ['name'],
      name: 'General information',
      hasErrors: true,
    },
    notificationSection: {
      errors: ['recipients'],
      name: 'Notification method',
      hasErrors: true,
    },
    scheduleSection: { errors: [], name: 'Schedule', hasErrors: false },
  });
});

// General Section
test('opens General Section on render', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  const general_header = within(
    screen.getByRole('tab', { expanded: true }),
  ).queryByText(/general information/i);
  expect(general_header).toBeInTheDocument();
});

test('renders all fields in General Section', () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  const name = screen.getByPlaceholderText(/enter alert name/i);
  const editors = screen.getByTestId('editors-select');
  const description = screen.getByPlaceholderText(
    /include description to be sent with alert/i,
  );
  const activeSwitch = screen.getByRole('switch');

  expect(name).toBeInTheDocument();
  expect(editors).toBeInTheDocument();
  expect(description).toBeInTheDocument();
  expect(activeSwitch).toBeInTheDocument();
});

// Alert Condition Section
/* A Note on textbox total numbers:
  Because the General Info panel is open by default, the Name and Description textboxes register as being in the document on all tests, thus the total number of textboxes in each subsequent panel's tests will always be n+2. This is most significant in the Alert Condition panel tests because the nature of the SQL field as a TextAreaContol component may only be queried by role */
test('opens Alert Condition Section on click', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('alert-condition-panel'));
  const alertConditionHeader = within(
    screen.getByRole('tab', { expanded: true }),
  ).queryByText(/alert condition/i);
  expect(alertConditionHeader).toBeInTheDocument();
});
test('renders all Alert Condition fields', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('alert-condition-panel'));
  const database = screen.getByRole('combobox', { name: /database/i });
  const sql = screen.getByRole('textbox');
  const condition = screen.getByRole('combobox', { name: /condition/i });
  const threshold = screen.getByRole('spinbutton');
  expect(database).toBeInTheDocument();
  expect(sql).toBeInTheDocument();
  expect(condition).toBeInTheDocument();
  expect(threshold).toBeInTheDocument();
  // Guard against a double border: passing type="number" leaks onto the inner
  // input and matches the StyledInputContainer input[type='number'] border rule.
  expect(threshold).not.toHaveAttribute('type', 'number');
});
test('keeps special characters in the alert database search', async () => {
  const sourceEndpoint = 'glob:*/api/v1/report/related/database?*';
  // More databases than one page holds, so the search has to reach the API.
  fetchMock.get(
    sourceEndpoint,
    { count: 1000, result: [{ value: 1, text: 'Sales' }] },
    { name: 'alert-source-search' },
  );
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('alert-condition-panel'));
  await userEvent.type(
    screen.getByRole('combobox', { name: /database/i }),
    'R&D #1 C++',
  );

  await waitFor(() => {
    const searches = fetchMock.callHistory
      .calls('alert-source-search')
      .map(({ url }) => rison.decode(new URL(url).searchParams.get('q')!));
    expect(searches).toContainEqual(
      expect.objectContaining({ filter: 'R&D #1 C++' }),
    );
  });
  fetchMock.removeRoute('alert-source-search');
});
test('disables condition threshold if not null condition is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('alert-condition-panel'));
  await screen.findByText(/smaller than/i);
  const condition = screen.getByRole('combobox', { name: /condition/i });
  const spinButton = screen.getByRole('spinbutton');
  expect(spinButton).toHaveValue('10');
  await comboboxSelect(
    condition,
    'not null',
    () => screen.getAllByText(/not null/i)[0],
  );
  expect(spinButton).toHaveValue('');
  expect(spinButton).toBeDisabled();
});

// Content Section
test('opens Contents Section on click', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  const contentsHeader = within(
    screen.getByRole('tab', { expanded: true }),
  ).queryByText(/contents/i);
  expect(contentsHeader).toBeInTheDocument();
});

test.each([false, true])(
  'explains draft dashboard access for dashboard content (report: %s)',
  async isReport => {
    render(
      <AlertReportModal {...generateMockedProps(isReport, true, true)} />,
      { useRedux: true },
    );
    await userEvent.click(screen.getByTestId('contents-panel'));
    await waitFor(() =>
      expect(screen.getByText('Draft dashboard access')).toBeVisible(),
    );
    expect(
      screen.getByText(/must be an Admin or an editor of this draft dashboard/),
    ).toBeVisible();
    await userEvent.click(
      screen.getByRole('combobox', { name: /select content type/i }),
    );
    await userEvent.click(screen.getByText('Chart', { selector: 'div' }));
    expect(
      screen.queryByText('Draft dashboard access'),
    ).not.toBeInTheDocument();
  },
);

test('renders screenshot options when dashboard is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, true)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  expect(
    screen.getByRole('combobox', { name: /select content type/i }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole('combobox', { name: /^dashboard(: |$)/i }),
  ).toBeInTheDocument();
  expect(screen.getByRole('spinbutton')).toBeInTheDocument();
  expect(
    screen.getByRole('checkbox', {
      name: /ignore cache when generating report/i,
    }),
  ).toBeInTheDocument();
});

test('renders tab selection when Dashboard is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, true)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  expect(
    screen.getByRole('combobox', { name: /select content type/i }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole('combobox', { name: /^dashboard(: |$)/i }),
  ).toBeInTheDocument();
  expect(screen.getAllByText(/select tab/i)).toHaveLength(1);
});

test('changes to content options when chart is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, true)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  const contentTypeSelector = screen.getByRole('combobox', {
    name: /select content type/i,
  });
  await comboboxSelect(contentTypeSelector, 'Chart', () =>
    screen.getByRole('combobox', { name: /^chart(: |$)/i }),
  );
  expect(
    screen.getByRole('combobox', {
      name: /select format/i,
    }),
  ).toBeInTheDocument();
});

test('removes ignore cache checkbox when chart is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, true)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  expect(
    screen.getByRole('checkbox', {
      name: /ignore cache when generating report/i,
    }),
  ).toBeInTheDocument();
  const contentTypeSelector = screen.getByRole('combobox', {
    name: /select content type/i,
  });
  await comboboxSelect(
    contentTypeSelector,
    'Chart',
    () => screen.getAllByText(/select chart/i)[0],
  );
  expect(
    screen.queryByRole('checkbox', {
      name: /ignore cache when generating report/i,
    }),
  ).not.toBeInTheDocument();
});

test('renders include link checkbox checked by default in create mode', async () => {
  render(<AlertReportModal {...generateMockedProps(true)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  const checkbox = await screen.findByRole('checkbox', {
    name: /include a link back to superset/i,
  });
  expect(checkbox).toBeChecked();
});

test('keeps include link checkbox when chart is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, true)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  const contentTypeSelector = screen.getByRole('combobox', {
    name: /select content type/i,
  });
  await comboboxSelect(
    contentTypeSelector,
    'Chart',
    () => screen.getAllByText(/select chart/i)[0],
  );
  expect(
    screen.getByRole('checkbox', {
      name: /include a link back to superset/i,
    }),
  ).toBeInTheDocument();
});

test('hydrates include link checkbox from a resource with include_cta false', async () => {
  fetchMock.get(
    'glob:*/api/v1/report/8',
    { result: { ...generateMockPayload(true), id: 8, include_cta: false } },
    { name: 'get-report-cta-false' },
  );

  render(
    <AlertReportModal
      {...generateMockedProps(false, true, true)}
      alert={{ ...validAlert, id: 8 }}
    />,
    { useRedux: true },
  );
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  expect(
    screen.getByRole('checkbox', {
      name: /include a link back to superset/i,
    }),
  ).not.toBeChecked();

  fetchMock.removeRoute('get-report-cta-false');
});

test('treats a resource without include_cta as checked', async () => {
  const { include_cta: _include_cta, ...payloadWithoutCta } =
    generateMockPayload(true);
  fetchMock.get(
    'glob:*/api/v1/report/9',
    { result: { ...payloadWithoutCta, id: 9 } },
    { name: 'get-report-cta-absent' },
  );

  render(
    <AlertReportModal
      {...generateMockedProps(false, true, true)}
      alert={{ ...validAlert, id: 9 }}
    />,
    { useRedux: true },
  );
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  expect(
    screen.getByRole('checkbox', {
      name: /include a link back to superset/i,
    }),
  ).toBeChecked();

  fetchMock.removeRoute('get-report-cta-absent');
});

test('open chart button opens explore with slice_id', async () => {
  // Render with an existing alert that has a chart selected
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));

  // Ensure chart is present
  await screen.findByText(/test chart/i);

  const openChartButton = screen.getByRole('button', {
    name: /open chart in new tab/i,
  });
  expect(openChartButton).toBeInTheDocument();

  const navSpy = jest
    .spyOn(navigationUtils, 'navigateTo')
    .mockImplementation(() => null);
  try {
    await userEvent.click(openChartButton);
    expect(navSpy).toHaveBeenCalledWith(
      expect.stringContaining('/explore/?slice_id=1'),
      { newWindow: true },
    );
  } finally {
    navSpy.mockRestore();
  }
});

test('open dashboard button opens dashboard url', async () => {
  // Render with an existing alert that has a dashboard selected
  render(<AlertReportModal {...generateMockedProps(false, true, true)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));

  // Ensure dashboard is present
  await screen.findByText(/test dashboard/i);

  const openDashButton = screen.getByRole('button', {
    name: /open dashboard in new tab/i,
  });
  expect(openDashButton).toBeInTheDocument();

  const navSpy = jest
    .spyOn(navigationUtils, 'navigateTo')
    .mockImplementation(() => null);
  try {
    await userEvent.click(openDashButton);
    expect(navSpy).toHaveBeenCalledWith(
      expect.stringContaining('/dashboard/1'),
      { newWindow: true },
    );
  } finally {
    navSpy.mockRestore();
  }
});

test('does not show screenshot width when csv is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test chart/i);
  const contentTypeSelector = screen.getByRole('combobox', {
    name: /select content type/i,
  });
  await comboboxSelect(contentTypeSelector, 'Chart', () =>
    screen.getByText(/select chart/i),
  );
  const reportFormatSelector = screen.getByRole('combobox', {
    name: /select format/i,
  });
  await comboboxSelect(
    reportFormatSelector,
    'CSV',
    () => screen.getAllByText(/Send as CSV/i)[0],
  );
  expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument();
});

test('does not show screenshot width when Excel is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test chart/i);
  const contentTypeSelector = screen.getByRole('combobox', {
    name: /select content type/i,
  });
  await comboboxSelect(contentTypeSelector, 'Chart', () =>
    screen.getByText(/select chart/i),
  );
  const reportFormatSelector = screen.getByRole('combobox', {
    name: /select format/i,
  });
  await comboboxSelect(
    reportFormatSelector,
    'Excel',
    () => screen.getAllByText(/Send as Excel/i)[0],
  );
  expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument();
});

test('clearing the chart selection resets the combobox value', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test chart/i);
  const chartCombobox = screen.getByRole('combobox', {
    name: /Chart: Test Chart/i,
  });
  const chartSelectRoot = chartCombobox.closest('.ant-select');
  expect(chartSelectRoot).toBeInTheDocument();
  await userEvent.click(
    within(chartSelectRoot as HTMLElement).getByLabelText('close-circle'),
  );
  await waitFor(() => {
    expect(
      within(chartSelectRoot as HTMLElement).queryByText(/test chart/i),
    ).not.toBeInTheDocument();
    expect(
      within(chartSelectRoot as HTMLElement).getByText(/select chart to use/i),
    ).toBeInTheDocument();
  });
});

test('shows screenshot width when PDF is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test chart/i);
  const contentTypeSelector = screen.getByRole('combobox', {
    name: /select content type/i,
  });
  await comboboxSelect(contentTypeSelector, 'Chart', () =>
    screen.getByText(/select chart/i),
  );
  const reportFormatSelector = screen.getByRole('combobox', {
    name: /select format/i,
  });
  await comboboxSelect(
    reportFormatSelector,
    'PDF',
    () => screen.getAllByText(/Send as PDF/i)[0],
  );
  expect(screen.getByText(/screenshot width/i)).toBeInTheDocument();
  const screenshotWidth = screen.getByRole('spinbutton');
  expect(screenshotWidth).toBeInTheDocument();
  // Guard against a double border: passing type="number" leaks onto the inner
  // input and matches the StyledInputContainer input[type='number'] border rule.
  expect(screenshotWidth).not.toHaveAttribute('type', 'number');
});

test('does not show screenshot width when excel is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test chart/i);
  const contentTypeSelector = screen.getByRole('combobox', {
    name: /select content type/i,
  });
  await comboboxSelect(contentTypeSelector, 'Chart', () =>
    screen.getByText(/select chart/i),
  );
  const reportFormatSelector = screen.getByRole('combobox', {
    name: /select format/i,
  });
  await comboboxSelect(
    reportFormatSelector,
    'XLSX',
    () => screen.getAllByText(/Send as Excel/i)[0],
  );
  expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument();
});

// Schedule Section
test('opens Schedule Section on click', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('schedule-panel'));
  const [scheduleHeader] = within(
    screen.getByRole('tab', { expanded: true }),
  ).queryAllByText(/schedule/i);
  expect(scheduleHeader).toBeInTheDocument();
});
test('renders default Schedule fields', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('schedule-panel'));
  const scheduleType = screen.getByRole('combobox', {
    name: /schedule type/i,
  });
  // Wait for timezone selector to render after delay
  const timezone = await screen.findByRole('combobox', {
    name: /timezone selector/i,
  });
  const logRetention = screen.getByRole('combobox', {
    name: /log retention/i,
  });
  const gracePeriod = screen.getByPlaceholderText(/time in seconds/i);
  expect(scheduleType).toBeInTheDocument();
  expect(timezone).toBeInTheDocument();
  expect(logRetention).toBeInTheDocument();
  expect(gracePeriod).toBeInTheDocument();
});
test('renders working timout as report', async () => {
  render(<AlertReportModal {...generateMockedProps(true, false, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('schedule-panel'));
  expect(screen.getByText(/working timeout/i)).toBeInTheDocument();
});
test('renders grace period as alert', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('schedule-panel'));
  expect(screen.getByText(/grace period/i)).toBeInTheDocument();
});
test('shows CRON Expression when CRON is selected', async () => {
  render(<AlertReportModal {...generateMockedProps(true, false, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('schedule-panel'));
  const scheduleTypeCombobox = screen.getByRole('combobox', {
    name: /schedule type/i,
  });
  await userEvent.click(scheduleTypeCombobox);
  await userEvent.type(scheduleTypeCombobox, 'cron schedule');
  // userEvent's `{enter}` key sequence isn't reliably picked up by
  // rc-select's keydown handler under jsdom; dispatch the key event
  // directly, same as closeDropdown() does for Escape in Select.test.tsx.
  fireEvent.keyDown(scheduleTypeCombobox, {
    key: 'Enter',
    code: 'Enter',
    keyCode: 13,
  });
  expect(screen.getByPlaceholderText(/cron expression/i)).toBeInTheDocument();
  expect(screen.getByPlaceholderText(/cron expression/i)).toBeInTheDocument();
});
test('defaults to day when CRON is not selected', async () => {
  render(<AlertReportModal {...generateMockedProps(true, false, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('schedule-panel'));
  const day = screen.getByText('day');
  expect(day).toBeInTheDocument();
});

// Notification Method Section
test('opens Notification Method Section on click', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('notification-method-panel'));
  const [notificationMethodHeader] = within(
    screen.getByRole('tab', { expanded: true }),
  ).queryAllByText(/notification method/i);
  expect(notificationMethodHeader).toBeInTheDocument();
});

test('renders all notification fields', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('notification-method-panel'));
  const notificationMethod = screen.getByRole('combobox', {
    name: /delivery method/i,
  });
  const recipients = screen.getByTestId('recipients');
  const addNotificationMethod = screen.getByText(
    /add another notification method/i,
  );
  expect(notificationMethod).toBeInTheDocument();
  expect(recipients).toBeInTheDocument();
  expect(addNotificationMethod).toBeInTheDocument();
});

test('adds another notification method section after clicking add notification method', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('notification-method-panel'));
  const addNotificationMethod = screen.getByText(
    /add another notification method/i,
  );
  await userEvent.click(addNotificationMethod);
  expect(
    screen.getAllByRole('combobox', {
      name: /delivery method/i,
    }).length,
  ).toBe(2);
});

test('removes notification method on clicking trash can', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('notification-method-panel'));
  const addNotificationMethod = screen.getByText(
    /add another notification method/i,
  );
  await userEvent.click(addNotificationMethod);
  await userEvent.click(
    screen.getByRole('button', { name: /remove notification method/i }),
  );
  expect(
    screen.getAllByRole('combobox', { name: /delivery method/i }).length,
  ).toBe(1);
});

test('renders dashboard filter dropdowns', async () => {
  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  const filterOptionDropdown = screen.getByRole('combobox', {
    name: /select filter/i,
  });
  expect(filterOptionDropdown).toBeInTheDocument();
});

// --------------- PHASE 2: Dashboard/Tab/Filter Interaction Tests ------------------

const tabsWithFilters = {
  result: {
    all_tabs: { TAB_1: 'Tab 1', TAB_2: 'Tab 2' },
    tab_tree: [
      { title: 'Tab 1', value: 'TAB_1' },
      { title: 'Tab 2', value: 'TAB_2' },
    ],
    native_filters: {
      all: [
        {
          id: 'NATIVE_FILTER-F1',
          name: 'Country Filter',
          filterType: 'filter_select',
          targets: [{ column: { name: 'country' }, datasetId: 1 }],
          adhoc_filters: [],
        },
        {
          id: 'NATIVE_FILTER-F2',
          name: 'City Filter',
          filterType: 'filter_select',
          targets: [{ column: { name: 'city' }, datasetId: 2 }],
          adhoc_filters: [],
        },
      ],
      TAB_1: [
        {
          id: 'NATIVE_FILTER-F1',
          name: 'Country Filter',
          filterType: 'filter_select',
          targets: [{ column: { name: 'country' }, datasetId: 1 }],
          adhoc_filters: [],
        },
      ],
      TAB_2: [
        {
          id: 'NATIVE_FILTER-F2',
          name: 'City Filter',
          filterType: 'filter_select',
          targets: [{ column: { name: 'city' }, datasetId: 2 }],
          adhoc_filters: [],
        },
      ],
    },
  },
};

const noTabsResponse = {
  result: {
    all_tabs: {},
    tab_tree: [],
    native_filters: {},
  },
};

test('dashboard with no tabs disables tab selector', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, noTabsResponse, { name: tabsEndpoint });

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  const tabSelector = document.querySelector('.ant-select-disabled');
  expect(tabSelector).toBeInTheDocument();
});

test('dashboard with no tabs and no filters hides filter add link', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, noTabsResponse, { name: tabsEndpoint });

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(tabsEndpoint).length).toBeGreaterThan(0);
  });

  // Tab selector should be disabled (no tabs)
  const disabledSelects = document.querySelectorAll('.ant-select-disabled');
  expect(disabledSelects.length).toBeGreaterThanOrEqual(1);

  // Filter Select should also be disabled (no filter options available)
  expect(disabledSelects.length).toBeGreaterThanOrEqual(2);

  // "Apply another dashboard filter" link should NOT appear
  // because noTabsResponse has empty native_filters ({})
  expect(
    screen.queryByText(/apply another dashboard filter/i),
  ).not.toBeInTheDocument();
});

test('dashboard switching resets tab and filter selections', async () => {
  // Return dashboard options so user can switch
  const dashboardOptions = {
    result: [
      { text: 'Test Dashboard', value: 1 },
      { text: 'Other Dashboard', value: 99 },
    ],
    count: 2,
  };
  fetchMock.removeRoute(dashboardEndpoint);
  fetchMock.get(dashboardEndpoint, dashboardOptions, {
    name: dashboardEndpoint,
  });
  fetchMock.removeRoute(reportDashboardEndpoint);
  fetchMock.get(reportDashboardEndpoint, dashboardOptions, {
    name: reportDashboardEndpoint,
  });

  // Dashboard 1 has tabs and filters
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });

  // Dashboard 99 has no tabs
  const tabs99 = 'glob:*/api/v1/dashboard/99/tabs';
  fetchMock.get(tabs99, noTabsResponse, { name: tabs99 });

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  // Wait for tabs endpoint call to complete (proves filter data is loaded)
  await waitFor(
    () => {
      expect(fetchMock.callHistory.calls(tabsEndpoint).length).toBeGreaterThan(
        0,
      );
    },
    { timeout: 5000 },
  );

  // Wait for tabs to load from dashboard 1
  await waitFor(() => {
    expect(screen.getAllByText(/select tab/i)).toHaveLength(1);
  });

  // Verify filters are available — this proves dashboard 1 has filter options
  const filterCombobox = await waitFor(() =>
    screen.getByRole('combobox', { name: /select filter/i }),
  );

  // Confirm the filter dropdown has options by opening it
  fireEvent.mouseDown(filterCombobox);
  await screen.findByText('Country Filter', {}, { timeout: 5000 });
  // Close the dropdown by pressing Escape
  fireEvent.keyDown(filterCombobox, { key: 'Escape' });

  // Switch to "Other Dashboard"
  const dashboardSelect = screen.getByRole('combobox', {
    name: /^dashboard(: |$)/i,
  });
  // Open the async dashboard select, wait for the options to load, then click
  // "Other Dashboard". Opening the AsyncSelect triggers an async fetch of the
  // dashboard options; the option only appears once that fetch resolves.
  await userEvent.click(dashboardSelect);
  const otherDashboardOption = await screen.findByText(
    'Other Dashboard',
    {},
    { timeout: 5000 },
  );
  await userEvent.click(otherDashboardOption);

  // Tab selector should reset: "Other Dashboard" has no tabs, so the tab
  // TreeSelect becomes disabled with no selected value. (In antd v6 a disabled
  // select does not render its placeholder text, so assert on the
  // disabled + empty-value state instead of the "Select a tab" placeholder.)
  await waitFor(
    () => {
      const treeSelect = document.querySelector('.ant-tree-select');
      expect(treeSelect).toHaveClass('ant-select-disabled');
      expect(
        treeSelect?.querySelector(
          '.ant-select-content-has-value, .ant-select-selection-item',
        ),
      ).not.toBeInTheDocument();
    },
    { timeout: 10000 },
  );

  // Filter row should reset to empty (no filter selected)
  await waitFor(() => {
    const filterSelects = screen.getAllByRole('combobox', {
      name: /select filter/i,
    });
    // Filter select should have no selected value (placeholder state)
    filterSelects.forEach(select => {
      const container = select.closest('.ant-select');
      expect(
        container?.querySelector(
          '.ant-select-content-has-value, .ant-select-selection-item',
        ),
      ).not.toBeInTheDocument();
    });
  });

  // Restore dashboard endpoints
  fetchMock.removeRoute(dashboardEndpoint);
  fetchMock.get(dashboardEndpoint, { result: [] }, { name: dashboardEndpoint });
  fetchMock.removeRoute(reportDashboardEndpoint);
  fetchMock.get(
    reportDashboardEndpoint,
    { result: [] },
    { name: reportDashboardEndpoint },
  );
  fetchMock.removeRoute(tabs99);
}, 45000);

test('different dashboard populates its own tabs and filters', async () => {
  // Set up a report (id:99) that uses dashboard 99 instead of dashboard 1.
  // This tests that the component correctly loads tabs and filters for a
  // different dashboard (the "dashboard B has its own data" case).
  const FETCH_REPORT_DASH99_ENDPOINT = 'glob:*/api/v1/report/99';
  fetchMock.get(FETCH_REPORT_DASH99_ENDPOINT, {
    result: {
      ...generateMockPayload(true),
      id: 99,
      type: 'Report',
      dashboard: { id: 99, dashboard_title: 'Other Dashboard' },
    },
  });

  // Dashboard 99 has its own tabs (Tab Alpha, Tab Beta) and a Region Filter
  const tabs99Endpoint = 'glob:*/api/v1/dashboard/99/tabs';
  const dash99Tabs = {
    result: {
      all_tabs: { TAB_A: 'Tab Alpha', TAB_B: 'Tab Beta' },
      tab_tree: [
        { title: 'Tab Alpha', value: 'TAB_A' },
        { title: 'Tab Beta', value: 'TAB_B' },
      ],
      native_filters: {
        all: [
          {
            id: 'NATIVE_FILTER-R1',
            name: 'Region Filter',
            filterType: 'filter_select',
            targets: [{ column: { name: 'region' }, datasetId: 3 }],
            adhoc_filters: [],
          },
        ],
        TAB_A: [
          {
            id: 'NATIVE_FILTER-R1',
            name: 'Region Filter',
            filterType: 'filter_select',
            targets: [{ column: { name: 'region' }, datasetId: 3 }],
            adhoc_filters: [],
          },
        ],
        TAB_B: [],
      },
    },
  };
  fetchMock.get(tabs99Endpoint, dash99Tabs, { name: 'tabs-99' });

  const props = generateMockedProps(true, true);
  const dash99Props = { ...props, alert: { ...validAlert, id: 99 } };

  render(<AlertReportModal {...dash99Props} />, { useRedux: true });

  await userEvent.click(screen.getByTestId('contents-panel'));
  // antd's Select renders a hidden measurement node alongside the visible
  // selection, so more than one element can match this text — just wait
  // until at least one instance renders.
  await screen.findAllByText(/other dashboard/i);

  // Wait for dashboard 99 tabs to load — increase timeout because the
  // component must first fetch /api/v1/report/99, then extract dashboard_id,
  // then fetch /api/v1/dashboard/99/tabs. This three-step async chain needs
  // more time in CI.
  await waitFor(
    () => {
      expect(fetchMock.callHistory.calls('tabs-99').length).toBeGreaterThan(0);
    },
    { timeout: 10000 },
  );

  // Tab selector should be enabled (dashboard 99 has tabs)
  await waitFor(() => {
    const treeSelect = document.querySelector('.ant-tree-select');
    expect(treeSelect).toBeInTheDocument();
    expect(treeSelect).not.toHaveClass('ant-select-disabled');
  });

  // Filter dropdown should show dashboard 99's "Region Filter"
  const filterSelect = await waitFor(() =>
    screen.getByRole('combobox', { name: /select filter/i }),
  );
  fireEvent.mouseDown(filterSelect);

  await screen.findByText('Region Filter', {}, { timeout: 5000 });

  // Dashboard 1's filters (Country/City) should NOT appear
  expect(screen.queryByText('Country Filter')).not.toBeInTheDocument();

  // Cleanup
  fetchMock.removeRoute(FETCH_REPORT_DASH99_ENDPOINT);
  fetchMock.removeRoute('tabs-99');
}, 45000);

test('dashboard tabs fetch failure shows error toast', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, 500, { name: tabsEndpoint });

  const store = createStore({}, reducerIndex);

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
    store,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  // Tab selector should remain disabled (no tabs loaded)
  const tabSelector = document.querySelector('.ant-select-disabled');
  expect(tabSelector).toBeInTheDocument();

  // Verify the tabs request was attempted
  const tabsCalls = fetchMock.callHistory.calls(tabsEndpoint);
  expect(tabsCalls.length).toBeGreaterThan(0);

  // Verify danger toast was dispatched for the fetch failure
  await waitFor(() => {
    const toasts = (store.getState() as any).messageToasts;
    expect(toasts.length).toBeGreaterThan(0);
    expect(
      toasts.some((t: { text: string }) =>
        t.text.includes('error retrieving dashboard tabs'),
      ),
    ).toBe(true);
  });
});

test('switching content type to chart hides tab and filter sections', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  // Tab selector and filter dropdowns should be visible for dashboard
  expect(screen.getAllByText(/select tab/i)).toHaveLength(1);
  expect(
    screen.getByRole('combobox', { name: /select filter/i }),
  ).toBeInTheDocument();

  // Switch to chart
  const contentTypeSelector = screen.getByRole('combobox', {
    name: /select content type/i,
  });
  await comboboxSelect(contentTypeSelector, 'Chart', () =>
    screen.getByRole('combobox', { name: /^chart(: |$)/i }),
  );

  // Tab and filter sections should be hidden
  expect(screen.queryByText(/select tab/i)).not.toBeInTheDocument();
  expect(
    screen.queryByRole('combobox', { name: /select filter/i }),
  ).not.toBeInTheDocument();
});

test('adding and removing dashboard filter rows', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  // Wait for filter options to load
  await waitFor(() => {
    expect(
      screen.getByRole('combobox', { name: /select filter/i }),
    ).toBeInTheDocument();
  });

  // Should start with 1 filter row
  const initialFilterSelects = screen.getAllByRole('combobox', {
    name: /select filter/i,
  });
  expect(initialFilterSelects).toHaveLength(1);

  const addFilterButton = screen.getByText(/apply another dashboard filter/i);
  await userEvent.click(addFilterButton);

  // Should now have 2 filter rows
  await waitFor(() => {
    expect(
      screen.getAllByRole('combobox', { name: /select filter/i }),
    ).toHaveLength(2);
  });

  // Remove the second filter row by clicking its delete icon
  const deleteIcons = document.querySelectorAll('.filters-trashcan');
  expect(deleteIcons.length).toBeGreaterThanOrEqual(2);
  fireEvent.click(deleteIcons[deleteIcons.length - 1]);

  // Should be back to 1 filter row
  await waitFor(() => {
    expect(
      screen.getAllByRole('combobox', { name: /select filter/i }),
    ).toHaveLength(1);
  });
});

test('alert shows condition section, report does not', () => {
  // Alerts also include condition and error-handling sections.
  const { unmount } = render(
    <AlertReportModal {...generateMockedProps(false)} />,
    { useRedux: true },
  );
  expect(screen.getAllByRole('tab')).toHaveLength(6);
  expect(screen.getByTestId('alert-condition-panel')).toBeInTheDocument();
  unmount();

  // Report has 5 sections (general, content, schedule, notification, error handling)
  render(<AlertReportModal {...generateMockedProps(true)} />, {
    useRedux: true,
  });
  expect(screen.getAllByRole('tab')).toHaveLength(5);
  expect(screen.queryByTestId('alert-condition-panel')).not.toBeInTheDocument();
});

test('submit includes conditionNotNull without threshold in alert payload', async () => {
  // Mock payload returns id:1, so updateResource PUTs to /api/v1/report/1
  fetchMock.put(
    'glob:*/api/v1/report/1',
    { id: 1, result: {} },
    { name: 'put-condition' },
  );

  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });

  // Wait for resource to load and all validation to pass
  await waitFor(
    () => {
      expect(
        screen.queryAllByRole('img', { name: /check-circle/i }),
      ).toHaveLength(5);
    },
    { timeout: 10000 },
  );

  // Open condition panel and select "not null"
  await userEvent.click(screen.getByTestId('alert-condition-panel'));
  await screen.findByText(/smaller than/i);
  const condition = screen.getByRole('combobox', { name: /condition/i });
  await comboboxSelect(
    condition,
    'not null',
    () => screen.getAllByText(/not null/i)[0],
  );

  // Wait for the threshold input to become disabled after "not null" selection —
  // in CI the state update from comboboxSelect can lag behind the DOM assertion.
  await waitFor(() => {
    expect(screen.getByRole('spinbutton')).toBeDisabled();
  });

  // Wait for Save to be enabled and click
  await waitFor(() => {
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
  });
  await userEvent.click(screen.getByRole('button', { name: /save/i }));

  // Verify the PUT payload
  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('put-condition');
    expect(calls.length).toBeGreaterThan(0);
  });

  const calls = fetchMock.callHistory.calls('put-condition');
  const body = JSON.parse(calls[calls.length - 1].options.body as string);
  expect(body.validator_type).toBe('not null');
  expect(body.validator_config_json).toEqual({});

  fetchMock.removeRoute('put-condition');
}, 45000);

test('submit includes include_cta false after unchecking the checkbox', async () => {
  // Mock payload returns id:1, so updateResource PUTs to /api/v1/report/1
  fetchMock.put(
    'glob:*/api/v1/report/1',
    { id: 1, result: {} },
    { name: 'put-include-cta' },
  );

  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });

  // Wait for resource to load and all validation to pass
  await waitFor(
    () => {
      expect(
        screen.queryAllByRole('img', { name: /check-circle/i }),
      ).toHaveLength(5);
    },
    { timeout: 10000 },
  );

  // Open the contents panel and uncheck the include link checkbox
  await userEvent.click(screen.getByTestId('contents-panel'));
  const checkbox = await screen.findByRole('checkbox', {
    name: /include a link back to superset/i,
  });
  expect(checkbox).toBeChecked();
  await userEvent.click(checkbox);
  await waitFor(() => {
    expect(checkbox).not.toBeChecked();
  });

  // Wait for Save to be enabled and click
  await waitFor(() => {
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
  });
  await userEvent.click(screen.getByRole('button', { name: /save/i }));

  // Verify the PUT payload
  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('put-include-cta');
    expect(calls.length).toBeGreaterThan(0);
  });

  const calls = fetchMock.callHistory.calls('put-include-cta');
  const body = JSON.parse(calls[calls.length - 1].options.body as string);
  expect(body.include_cta).toBe(false);

  fetchMock.removeRoute('put-include-cta');
}, 45000);

test('keeps the link choice when an existing alert turns attachments off', async () => {
  fetchMock.put(
    'glob:*/api/v1/report/1',
    { id: 1, result: {} },
    { name: 'put-attachment-free-link' },
  );

  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await waitFor(() => {
    expect(
      screen.queryAllByRole('img', { name: /check-circle/i }),
    ).toHaveLength(5);
  });
  await userEvent.click(screen.getByTestId('contents-panel'));

  const checkbox = await screen.findByRole('checkbox', {
    name: /include a link back to superset/i,
  });
  await userEvent.click(checkbox);
  await userEvent.click(
    screen.getByRole('switch', { name: 'Include attachment' }),
  );
  expect(checkbox).toBeInTheDocument();
  expect(checkbox).not.toBeChecked();

  await userEvent.click(screen.getByRole('button', { name: /save/i }));
  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls('put-attachment-free-link'),
    ).toHaveLength(1);
  });
  const [call] = fetchMock.callHistory.calls('put-attachment-free-link');
  const body = JSON.parse(call.options.body as string);
  expect(body.report_format).toBe('NONE');
  expect(body.include_cta).toBe(false);
  expect(body).not.toHaveProperty('chart');
  expect(body).not.toHaveProperty('dashboard');

  fetchMock.removeRoute('put-attachment-free-link');
}, 45000);

test('edit mode submit uses PUT and excludes read-only fields', async () => {
  // Mock payload returns id:1, so updateResource PUTs to /api/v1/report/1
  fetchMock.put(
    'glob:*/api/v1/report/1',
    { id: 1, result: {} },
    { name: 'put-edit' },
  );

  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });

  // Wait for resource to load and all validation to pass
  await waitFor(() => {
    expect(
      screen.queryAllByRole('img', { name: /check-circle/i }),
    ).toHaveLength(5);
  });

  await waitFor(() => {
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
  });
  await userEvent.click(screen.getByRole('button', { name: /save/i }));

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('put-edit');
    expect(calls.length).toBeGreaterThan(0);
  });

  const calls = fetchMock.callHistory.calls('put-edit');
  const body = JSON.parse(calls[calls.length - 1].options.body as string);

  // Edit mode strips these read-only fields
  expect(body).not.toHaveProperty('id');
  expect(body).not.toHaveProperty('created_by');
  expect(body).not.toHaveProperty('last_eval_dttm');
  expect(body).not.toHaveProperty('last_state');
  expect(body).not.toHaveProperty('last_value');
  expect(body).not.toHaveProperty('last_value_row_json');

  // Core fields remain
  expect(body.type).toBe('Alert');
  expect(body.name).toBe('Test Alert');

  // Recipients from the loaded resource should be in payload
  expect(body.recipients).toBeDefined();
  expect(body.recipients.length).toBeGreaterThan(0);
  expect(body.recipients[0].type).toBe('Email');

  fetchMock.removeRoute('put-edit');
});

test('edit mode preserves extra.dashboard tab/filter state in payload', async () => {
  // Report 3 has extra.dashboard.nativeFilters + anchor:'TAB_1'
  fetchMock.put(
    'glob:*/api/v1/report/3',
    { id: 3, result: {} },
    { name: 'put-extra-dashboard' },
  );

  // Provide tabs so TAB_1 is in allTabs and anchor is preserved
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });

  const props = {
    ...generateMockedProps(true, true, true),
    alert: { ...validAlert, id: 3 },
  };

  render(<AlertReportModal {...props} />, {
    useRedux: true,
  });

  // Wait for Save to be enabled (report type has fewer validation sections)
  await waitFor(
    () => {
      expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
    },
    { timeout: 10000 },
  );
  await userEvent.click(screen.getByRole('button', { name: /save/i }));

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('put-extra-dashboard');
    expect(calls.length).toBeGreaterThan(0);
  });

  const calls = fetchMock.callHistory.calls('put-extra-dashboard');
  const body = JSON.parse(calls[calls.length - 1].options.body as string);

  // extra.dashboard structure must be preserved in the payload
  expect(body.extra).toBeDefined();
  expect(body.extra.dashboard).toBeDefined();
  expect(body.extra.dashboard.nativeFilters).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ nativeFilterId: 'NATIVE_FILTER-abc123' }),
    ]),
  );
  expect(body.extra.dashboard.anchor).toBe('TAB_1');

  fetchMock.removeRoute('put-extra-dashboard');
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    { result: { all_tabs: {}, tab_tree: [] } },
    { name: tabsEndpoint },
  );
});

test('create mode submits POST and calls onAdd with response', async () => {
  fetchMock.post(
    'glob:*/api/v1/report/',
    { id: 100, result: {} },
    { name: 'create-post' },
  );

  const props = generateMockedProps(true); // isReport, create mode (no alert)
  const onAdd = jest.fn();
  const createProps = { ...props, onAdd };

  render(<AlertReportModal {...createProps} />, {
    useRedux: true,
    initialState: {
      user: {
        userId: 1,
        firstName: 'Superset',
        lastName: 'Admin',
        email: 'admin@example.com',
        username: 'admin',
        roles: { Admin: [] },
        permissions: {},
      },
    },
  });

  expect(screen.getByText('Add report')).toBeInTheDocument();

  // Fill name — fireEvent.change is instant vs userEvent.type firing 13
  // individual keystroke events, keeping this test well under the 20s timeout.
  const nameInput = screen.getByPlaceholderText(/enter report name/i);
  fireEvent.change(nameInput, { target: { value: 'My New Report' } });

  // Open contents panel — content type defaults to Dashboard
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByRole('combobox', { name: /select content type/i });

  // Switch content type to Chart (default is Dashboard)
  const contentTypeSelect = screen.getByRole('combobox', {
    name: /select content type/i,
  });
  await userEvent.click(contentTypeSelect);
  const chartOption = await screen.findByText('Chart');
  await userEvent.click(chartOption);

  // Select a chart from the chart combobox
  const chartSelect = await screen.findByRole('combobox', {
    name: /^chart(: |$)/i,
  });
  await userEvent.type(chartSelect, 'table');
  const tableChart = await screen.findByText('table chart');
  await userEvent.click(tableChart);

  // Open notification panel and set recipient email
  await userEvent.click(screen.getByTestId('notification-method-panel'));
  await addAsyncSelectValue(
    /email recipients/i,
    'test@example.com',
    reportUsersEndpoint,
  );

  // Wait for Add button to be enabled (use exact name to avoid matching
  // "Add CC Recipients" and "Add BCC Recipients" buttons)
  await waitFor(
    () => {
      expect(screen.getByRole('button', { name: 'Add' })).toBeEnabled();
    },
    { timeout: 5000 },
  );

  await userEvent.click(screen.getByRole('button', { name: 'Add' }));

  // Verify POST was called (not PUT)
  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('create-post');
    expect(calls.length).toBeGreaterThan(0);
  });

  const calls = fetchMock.callHistory.calls('create-post');
  const body = JSON.parse(calls[0].options.body as string);

  expect(body.type).toBe('Report');
  expect(body.name).toBe('My New Report');
  expect(body.chart).toBe(1);
  expect(body.editors).toEqual([1]);
  // Chart content type means dashboard is null (mutually exclusive)
  expect(body.dashboard).toBeNull();
  expect(body.recipients).toBeDefined();
  expect(body.recipients[0].type).toBe('Email');
  expect(body.recipients[0].recipient_config_json.target).toBe(
    'test@example.com',
  );

  // Verify onAdd was called with the response id
  await waitFor(() => {
    expect(onAdd).toHaveBeenCalledWith(100);
  });

  fetchMock.removeRoute('create-post');
}, 45000);

test('create mode defaults to dashboard content type with chart null', async () => {
  // Coverage strategy: the create-mode POST pathway is tested via the chart
  // POST test above. The dashboard content payload (dashboard=value, chart=null)
  // is tested via the edit-mode PUT test below. This test verifies that create
  // mode reports default to Dashboard content type, completing the coverage:
  //   create POST method ← chart POST test
  //   dashboard payload shape ← edit-mode dashboard PUT test
  //   default content type = Dashboard ← THIS test

  const props = generateMockedProps(true); // isReport, create mode
  render(<AlertReportModal {...props} />, { useRedux: true });

  await userEvent.click(screen.getByTestId('contents-panel'));
  const contentTypeSelect = await screen.findByRole('combobox', {
    name: /select content type/i,
  });

  // Default content type should be "Dashboard" (not "Chart")
  const selectedItem = contentTypeSelect
    .closest('.ant-select')
    ?.querySelector(
      '.ant-select-content-has-value, .ant-select-selection-item',
    );
  expect(selectedItem).toBeInTheDocument();
  expect(selectedItem?.textContent).toBe('Dashboard');

  // Dashboard selector should be rendered (not chart selector)
  expect(
    screen.getByRole('combobox', { name: /^dashboard(: |$)/i }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('combobox', { name: /^chart(: |$)/i }),
  ).not.toBeInTheDocument();
});

test('dashboard content type submits dashboard id and null chart', async () => {
  // Use a custom alert prop with dashboard content from the start,
  // matching the fetched resource shape (FETCH_DASHBOARD_ENDPOINT).
  const dashboardAlert: AlertObject = {
    ...validAlert,
    id: 1,
    dashboard_id: 1,
    chart_id: 0,
    dashboard: {
      id: 1,
      value: 1,
      label: 'Test Dashboard',
      dashboard_title: 'Test Dashboard',
    } as any,
    chart: undefined as any,
  };

  fetchMock.put(
    'glob:*/api/v1/report/1',
    { id: 1, result: {} },
    { name: 'put-dashboard-payload' },
  );

  const props = generateMockedProps(false, false);
  const editProps = { ...props, alert: dashboardAlert };

  render(<AlertReportModal {...editProps} />, {
    useRedux: true,
  });

  // Wait for resource to load and all validation to pass
  await waitFor(
    () => {
      expect(
        screen.queryAllByRole('img', { name: /check-circle/i }),
      ).toHaveLength(5);
    },
    { timeout: 5000 },
  );

  await waitFor(() => {
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
  });
  await userEvent.click(screen.getByRole('button', { name: /save/i }));

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls('put-dashboard-payload');
    expect(calls.length).toBeGreaterThan(0);
  });

  const calls = fetchMock.callHistory.calls('put-dashboard-payload');
  const body = JSON.parse(calls[calls.length - 1].options.body as string);

  // Dashboard payload: dashboard field is the numeric ID, chart is null
  expect(body.dashboard).toBe(1);
  expect(body.chart).toBeNull();
  expect(body.name).toBe('Test Alert');
  expect(body.recipients).toBeDefined();

  fetchMock.removeRoute('put-dashboard-payload');
});

// --------------- Existing filter reappear test ------------------

test('filter reappears in dropdown after clearing with X icon', async () => {
  const chartDataEndpoint = 'glob:*/api/v1/chart/data*';

  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    {
      result: {
        all_tabs: { tab1: 'Tab 1' },
        tab_tree: [{ title: 'Tab 1', value: 'tab1' }],
        native_filters: {
          all: [
            {
              id: 'NATIVE_FILTER-test1',
              name: 'Test Filter 1',
              filterType: 'filter_select',
              targets: [{ column: { name: 'test_column_1' } }],
              adhoc_filters: [],
            },
          ],
          tab1: [
            {
              id: 'NATIVE_FILTER-test2',
              name: 'Test Filter 2',
              filterType: 'filter_select',
              targets: [{ column: { name: 'test_column_2' } }],
              adhoc_filters: [],
            },
          ],
        },
      },
    },
    { name: tabsEndpoint },
  );

  fetchMock.post(
    chartDataEndpoint,
    { result: [{ data: [] }] },
    {
      name: 'clear-icon-chart-data',
    },
  );

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  // Wait for tabs endpoint to be called so filter options are populated before
  // opening the dropdown — in CI the async chain (fetch report → set dashboard →
  // fetch tabs → set filter options) can lag behind the UI interactions.
  await waitFor(
    () => {
      const tabsCalls = fetchMock.callHistory.calls(tabsEndpoint);
      expect(tabsCalls.length).toBeGreaterThan(0);
    },
    { timeout: 5000 },
  );

  const filterDropdown = screen.getByRole('combobox', {
    name: /select filter/i,
  });
  expect(filterDropdown).toBeInTheDocument();

  // Value selector should be disabled before any filter is selected
  const valueSelect = screen.getByRole('combobox', { name: /select value/i });
  expect(valueSelect.closest('.ant-select')).toHaveClass('ant-select-disabled');

  // Open dropdown and find filter option. Use waitFor to retry mouseDown
  // because Ant Design Select may not open on the first attempt in CI.
  let filterOption: HTMLElement;
  await waitFor(
    () => {
      fireEvent.mouseDown(filterDropdown);
      filterOption = screen.getByText('Test Filter 1');
      expect(filterOption).toBeInTheDocument();
    },
    { timeout: 10000 },
  );

  await userEvent.click(filterOption!);

  await waitFor(() => {
    const selectionItem = document.querySelector(
      selectedValueSelector('Test Filter 1'),
    );
    expect(selectionItem).toBeInTheDocument();
  });

  // After selecting a filter, getChartDataRequest resolves and value selector becomes enabled
  await waitFor(() => {
    expect(valueSelect.closest('.ant-select')).not.toHaveClass(
      'ant-select-disabled',
    );
  });

  const selectContainer = filterDropdown.closest('.ant-select');

  const clearIcon = selectContainer?.querySelector(
    '.ant-select-clear [aria-label="close-circle"]',
  );
  expect(clearIcon).toBeInTheDocument();
  await userEvent.click(clearIcon as Element);

  await waitFor(() => {
    const selectionItem = document.querySelector(
      selectedValueSelector('Test Filter 1'),
    );
    expect(selectionItem).not.toBeInTheDocument();
  });

  // After clearing, value selector should be disabled again (optionFilterValues reset)
  await waitFor(() => {
    expect(valueSelect.closest('.ant-select')).toHaveClass(
      'ant-select-disabled',
    );
  });

  // Re-open the dropdown — the filter should reappear as an option.
  // Use waitFor to retry the mouseDown + text check because Ant Design
  // may still be processing the clear event internally.
  await waitFor(
    () => {
      fireEvent.mouseDown(filterDropdown);
      expect(screen.getByText('Test Filter 1')).toBeInTheDocument();
    },
    { timeout: 10000 },
  );
}, 45000);

test.each(['older', 'latest'] as const)(
  'overlapping filter requests preserve the latest selection when %s finishes first',
  async firstToFinish => {
    fetchMock.removeRoute(tabsEndpoint);
    fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });

    type Response = {
      json: { result: { data: { country: string }[] }[] };
    };
    let resolveOlder!: (response: Response) => void;
    let resolveLatest!: (response: Response) => void;
    const olderRequest = new Promise<Response>(resolve => {
      resolveOlder = resolve;
    });
    const latestRequest = new Promise<Response>(resolve => {
      resolveLatest = resolve;
    });
    mockGetChartDataRequest
      .mockReturnValueOnce(olderRequest)
      .mockReturnValueOnce(latestRequest);

    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      useRedux: true,
    });
    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);

    const filterSelect = screen.getByRole('combobox', {
      name: /select filter/i,
    });
    const valueSelect = screen.getByRole('combobox', {
      name: /select value/i,
    });
    const selectCountry = async () => {
      fireEvent.mouseDown(filterSelect);
      await userEvent.click(await screen.findByText('Country Filter'));
    };
    await waitFor(() => expect(filterSelect).toBeEnabled());
    await selectCountry();
    await waitFor(() =>
      expect(mockGetChartDataRequest).toHaveBeenCalledTimes(1),
    );
    expect(valueSelect).toBeDisabled();

    const clearIcon = filterSelect
      .closest('.ant-select')!
      .querySelector('.ant-select-clear [aria-label="close-circle"]')!;
    await userEvent.click(clearIcon);
    await selectCountry();
    await waitFor(() =>
      expect(mockGetChartDataRequest).toHaveBeenCalledTimes(2),
    );

    const olderResponse: Response = {
      json: { result: [{ data: [{ country: 'Stale country' }] }] },
    };
    const latestResponse: Response = {
      json: { result: [{ data: [{ country: 'Latest country' }] }] },
    };
    if (firstToFinish === 'older') {
      await act(async () => {
        resolveOlder(olderResponse);
        await olderRequest;
      });
      expect(valueSelect).toBeDisabled();
      expect(
        valueSelect.closest('.ant-select')!.querySelector('[aria-busy="true"]'),
      ).toBeInTheDocument();
    }

    await act(async () => {
      resolveLatest(latestResponse);
      await latestRequest;
    });
    await waitFor(() => expect(valueSelect).toBeEnabled());

    if (firstToFinish === 'latest') {
      await act(async () => {
        resolveOlder(olderResponse);
        await olderRequest;
      });
    }

    fireEvent.mouseDown(valueSelect);
    expect(await screen.findByText('Latest country')).toBeInTheDocument();
    expect(screen.queryByText('Stale country')).not.toBeInTheDocument();
    expect(
      valueSelect.closest('.ant-select')!.querySelector('[aria-busy="true"]'),
    ).not.toBeInTheDocument();
  },
);

test.each(['after success', 'during body parsing'])(
  'an older filter request rejection %s does not replace the latest options with an error',
  async timing => {
    fetchMock.removeRoute(tabsEndpoint);
    fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });

    type ChartDataResponse = {
      json: { result: { data: { country: string }[] }[] };
    };
    let rejectOlder!: (error: Error | Response) => void;
    let resolveLatest!: (response: ChartDataResponse) => void;
    const olderRequest = new Promise<ChartDataResponse>((_, reject) => {
      rejectOlder = reject;
    });
    const latestRequest = new Promise<ChartDataResponse>(resolve => {
      resolveLatest = resolve;
    });
    mockGetChartDataRequest
      .mockReturnValueOnce(olderRequest)
      .mockReturnValueOnce(latestRequest);

    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      useRedux: true,
    });
    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);

    const filterSelect = screen.getByRole('combobox', {
      name: /select filter/i,
    });
    const valueSelect = screen.getByRole('combobox', {
      name: /select value/i,
    });
    const selectCountry = async () => {
      fireEvent.mouseDown(filterSelect);
      await userEvent.click(await screen.findByText('Country Filter'));
    };
    await waitFor(() => expect(filterSelect).toBeEnabled());
    await selectCountry();
    await waitFor(() =>
      expect(mockGetChartDataRequest).toHaveBeenCalledTimes(1),
    );

    let resolveErrorBody!: (body: { message: string }) => void;
    const errorBody = new Promise<{ message: string }>(resolve => {
      resolveErrorBody = resolve;
    });
    const olderError = new Response('', { status: 500 });
    const clonedError = olderError.clone();
    const readErrorBody = jest
      .spyOn(clonedError, 'json')
      .mockReturnValue(errorBody);
    jest.spyOn(olderError, 'clone').mockReturnValue(clonedError);
    if (timing === 'during body parsing') {
      await act(async () => {
        rejectOlder(olderError);
        await olderRequest.catch(() => {});
      });
      await waitFor(() => expect(readErrorBody).toHaveBeenCalledTimes(1));
    }

    const clearIcon = filterSelect
      .closest('.ant-select')!
      .querySelector('.ant-select-clear [aria-label="close-circle"]')!;
    await userEvent.click(clearIcon);
    await selectCountry();
    await waitFor(() =>
      expect(mockGetChartDataRequest).toHaveBeenCalledTimes(2),
    );

    await act(async () => {
      resolveLatest({
        json: { result: [{ data: [{ country: 'Latest country' }] }] },
      });
      await latestRequest;
    });
    await waitFor(() => expect(valueSelect).toBeEnabled());

    await act(async () => {
      if (timing === 'during body parsing') {
        resolveErrorBody({ message: 'Older request failed' });
        await errorBody;
      } else {
        rejectOlder(new Error('Older request failed'));
        await olderRequest.catch(() => {});
      }
    });

    expect(valueSelect).toBeEnabled();
    expect(
      valueSelect.closest('.ant-select')!.querySelector('[aria-busy="true"]'),
    ).not.toBeInTheDocument();
    fireEvent.mouseDown(valueSelect);
    const latestCountryOption = await screen.findByText('Latest country');
    expect(latestCountryOption).toBeInTheDocument();
    await userEvent.click(latestCountryOption);
    expect(screen.queryByText('Cannot load filter')).not.toBeInTheDocument();
    expect(screen.queryByText('Network error')).not.toBeInTheDocument();
  },
);

test('pending filter options follow the filter when an earlier row is deleted', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });
  let resolveCity!: (response: {
    json: { result: { data: { city: string }[] }[] };
  }) => void;
  const cityRequest = new Promise<{
    json: { result: { data: { city: string }[] }[] };
  }>(resolve => {
    resolveCity = resolve;
  });
  mockGetChartDataRequest
    .mockResolvedValueOnce({
      json: { result: [{ data: [{ country: 'US' }] }] },
    })
    .mockReturnValueOnce(cityRequest);

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  const countrySelect = screen.getByRole('combobox', {
    name: /select filter/i,
  });
  await waitFor(() => expect(countrySelect).toBeEnabled());
  fireEvent.mouseDown(countrySelect);
  await userEvent.click(await screen.findByText('Country Filter'));
  await waitFor(() =>
    expect(
      screen.getByRole('combobox', { name: /select value/i }),
    ).toBeEnabled(),
  );
  await userEvent.click(screen.getByText(/apply another dashboard filter/i));
  fireEvent.mouseDown(
    screen.getAllByRole('combobox', { name: /select filter/i })[1],
  );
  const dropdowns = document.querySelectorAll('.ant-select-dropdown');
  await userEvent.click(
    await within(dropdowns[dropdowns.length - 1] as HTMLElement).findByText(
      'City Filter',
    ),
  );
  await waitFor(() => expect(mockGetChartDataRequest).toHaveBeenCalledTimes(2));
  fireEvent.click(document.querySelectorAll('.filters-trashcan')[0]);
  expect(
    screen.getAllByRole('combobox', { name: /select filter/i }),
  ).toHaveLength(1);
  const valueSelect = screen.getByRole('combobox', { name: /select value/i });
  expect(valueSelect).toBeDisabled();
  expect(
    valueSelect.closest('.ant-select')!.querySelector('[aria-busy="true"]'),
  ).toBeInTheDocument();
  await act(async () => {
    resolveCity({ json: { result: [{ data: [{ city: 'London' }] }] } });
    await cityRequest;
  });
  await waitFor(() => expect(valueSelect).toBeEnabled());
  fireEvent.mouseDown(valueSelect);
  expect(await screen.findByText('London')).toBeInTheDocument();
});

test.each(
  ['Country', 'City'].flatMap(first =>
    ['success', 'failure'].map(outcome => ({ first, outcome })),
  ),
)(
  'concurrent filters keep independent loading states when $first finishes with $outcome',
  async ({ first, outcome }) => {
    fetchMock.removeRoute(tabsEndpoint);
    fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });
    type FilterResponse = {
      json: { result: { data: Record<string, string>[] }[] };
    };
    const createRequest = () => {
      let resolve!: (response: FilterResponse) => void;
      let reject!: (error: Error) => void;
      const promise = new Promise<FilterResponse>(
        (resolvePromise, rejectPromise) => {
          resolve = resolvePromise;
          reject = rejectPromise;
        },
      );
      return { promise, resolve, reject };
    };
    const country = createRequest();
    const city = createRequest();
    mockGetChartDataRequest
      .mockReturnValueOnce(country.promise)
      .mockReturnValueOnce(city.promise);
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      useRedux: true,
    });
    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);
    const countrySelect = screen.getByRole('combobox', {
      name: /select filter/i,
    });
    await waitFor(() => expect(countrySelect).toBeEnabled());
    fireEvent.mouseDown(countrySelect);
    await userEvent.click(await screen.findByText('Country Filter'));
    await userEvent.click(screen.getByText(/apply another dashboard filter/i));
    const [, citySelect] = screen.getAllByRole('combobox', {
      name: /select filter/i,
    });
    fireEvent.mouseDown(citySelect);
    const dropdowns = document.querySelectorAll('.ant-select-dropdown');
    await userEvent.click(
      await within(dropdowns[dropdowns.length - 1] as HTMLElement).findByText(
        'City Filter',
      ),
    );
    await waitFor(() =>
      expect(mockGetChartDataRequest).toHaveBeenCalledTimes(2),
    );
    const [countryValue, cityValue] = screen.getAllByRole('combobox', {
      name: /select value/i,
    });
    [countryValue, cityValue].forEach(select => {
      expect(select).toBeDisabled();
      expect(
        select.closest('.ant-select')!.querySelector('[aria-busy="true"]'),
      ).toBeInTheDocument();
    });
    const firstRequest = first === 'Country' ? country : city;
    const remainingRequest = first === 'Country' ? city : country;
    const firstValue = first === 'Country' ? countryValue : cityValue;
    const remainingValue = first === 'Country' ? cityValue : countryValue;
    const firstData: Record<string, string> =
      first === 'Country' ? { country: 'USA' } : { city: 'London' };
    const remainingData: Record<string, string> =
      first === 'Country' ? { city: 'London' } : { country: 'USA' };
    await act(async () => {
      if (outcome === 'success') {
        firstRequest.resolve({ json: { result: [{ data: [firstData] }] } });
      } else {
        firstRequest.reject(new Error(`${first} request failed`));
      }
      await firstRequest.promise.catch(() => {});
    });
    expect(remainingValue).toBeDisabled();
    expect(
      remainingValue
        .closest('.ant-select')!
        .querySelector('[aria-busy="true"]'),
    ).toBeInTheDocument();
    if (outcome === 'success') {
      expect(firstValue).toBeEnabled();
      expect(
        firstValue.closest('.ant-select')!.querySelector('[aria-busy="true"]'),
      ).not.toBeInTheDocument();
      fireEvent.mouseDown(firstValue);
      await userEvent.click(
        await screen.findByText(first === 'Country' ? 'USA' : 'London'),
      );
    } else {
      expect(screen.getByText('Cannot load filter')).toBeInTheDocument();
      expect(firstValue).not.toBeInTheDocument();
    }
    await act(async () => {
      remainingRequest.resolve({
        json: { result: [{ data: [remainingData] }] },
      });
      await remainingRequest.promise;
    });
    expect(remainingValue).toBeEnabled();
    expect(
      remainingValue
        .closest('.ant-select')!
        .querySelector('[aria-busy="true"]'),
    ).not.toBeInTheDocument();
    fireEvent.mouseDown(remainingValue);
    await userEvent.click(
      await screen.findByText(first === 'Country' ? 'London' : 'USA'),
    );
    if (outcome === 'failure') {
      expect(screen.getByText('Cannot load filter')).toBeInTheDocument();
    } else {
      expect(screen.queryByText('Cannot load filter')).not.toBeInTheDocument();
    }
  },
);

test('deleting an earlier row preserves a later filter error', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });
  mockGetChartDataRequest
    .mockResolvedValueOnce({
      json: { result: [{ data: [{ country: 'US' }] }] },
    })
    .mockRejectedValueOnce(new Error('City request failed'));

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  const countrySelect = screen.getByRole('combobox', {
    name: /select filter/i,
  });
  await waitFor(() => expect(countrySelect).toBeEnabled());
  fireEvent.mouseDown(countrySelect);
  await userEvent.click(await screen.findByText('Country Filter'));
  await waitFor(() =>
    expect(
      screen.getByRole('combobox', { name: /select value/i }),
    ).toBeEnabled(),
  );
  await userEvent.click(screen.getByText(/apply another dashboard filter/i));
  fireEvent.mouseDown(
    screen.getAllByRole('combobox', { name: /select filter/i })[1],
  );
  const dropdowns = document.querySelectorAll('.ant-select-dropdown');
  await userEvent.click(
    await within(dropdowns[dropdowns.length - 1] as HTMLElement).findByText(
      'City Filter',
    ),
  );

  expect(await screen.findByText('Cannot load filter')).toBeInTheDocument();
  fireEvent.click(document.querySelectorAll('.filters-trashcan')[0]);

  expect(
    screen.getAllByRole('combobox', { name: /select filter/i }),
  ).toHaveLength(1);
  expect(screen.getByText('Cannot load filter')).toBeInTheDocument();
  expect(
    screen.queryByRole('combobox', { name: /select value/i }),
  ).not.toBeInTheDocument();
});

test.each(
  ['filter_select', 'filter_timegrain', 'filter_timecolumn'].flatMap(
    filterType => [
      {
        filterType,
        error: new Error('Failed to load'),
        errorTitle: 'Cannot load filter',
      },
      {
        filterType,
        error: new TypeError('Failed to fetch'),
        errorTitle: 'Network error',
      },
    ],
  ),
)(
  '$filterType request failure shows $errorTitle and clears it on a new selection',
  async ({ filterType, error, errorTitle }) => {
    const filters = tabsWithFilters.result.native_filters.all.map(filter => ({
      ...filter,
      filterType,
    }));
    fetchMock.removeRoute(tabsEndpoint);
    fetchMock.get(
      tabsEndpoint,
      {
        result: {
          ...tabsWithFilters.result,
          native_filters: { all: filters, TAB_1: filters, TAB_2: filters },
        },
      },
      { name: tabsEndpoint },
    );
    mockGetChartDataRequest.mockRejectedValueOnce(error);
    const store = createStore({}, reducerIndex);
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      store,
    });
    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);
    const filterSelect = screen.getByRole('combobox', {
      name: /select filter/i,
    });
    await waitFor(() => expect(filterSelect).toBeEnabled());
    fireEvent.mouseDown(filterSelect);
    await userEvent.click(await screen.findByText('Country Filter'));
    expect(await screen.findByText(errorTitle)).toBeInTheDocument();
    expect(
      screen.queryByRole('combobox', { name: /select value/i }),
    ).not.toBeInTheDocument();
    expect(
      (store.getState() as Record<string, unknown>).messageToasts,
    ).toHaveLength(0);
    await userEvent.click(
      filterSelect
        .closest('.ant-select')!
        .querySelector('.ant-select-clear [aria-label="close-circle"]')!,
    );
    mockGetChartDataRequest.mockResolvedValueOnce({
      json: {
        result: [
          {
            data:
              filterType === 'filter_timecolumn'
                ? [
                    {
                      country: 'US',
                      duration: 'P1D',
                      name: 'Day',
                      dtype: 2,
                      column_name: 'created_at',
                      verbose_name: 'Created at',
                    },
                    {
                      dtype: 1,
                      column_name: 'country',
                      verbose_name: 'Country text',
                    },
                    { dtype: 2, column_name: 'updated_at' },
                  ]
                : [{ country: 'US', duration: 'P1D', name: 'Day' }],
          },
        ],
      },
    });
    expect(screen.queryByText(errorTitle)).not.toBeInTheDocument();
    fireEvent.mouseDown(filterSelect);
    await userEvent.click(await screen.findByText('Country Filter'));
    await waitFor(() =>
      expect(
        screen.getByRole('combobox', { name: /select value/i }),
      ).toBeEnabled(),
    );
    fireEvent.mouseDown(
      screen.getByRole('combobox', { name: /select value/i }),
    );
    expect(
      await screen.findByText(
        filterType === 'filter_select'
          ? 'US'
          : filterType === 'filter_timegrain'
            ? 'Day'
            : 'Created at',
      ),
    ).toBeInTheDocument();
    if (filterType === 'filter_timecolumn') {
      expect(screen.getByText('updated_at')).toBeInTheDocument();
      expect(screen.queryByText('Country text')).not.toBeInTheDocument();
      await userEvent.click(screen.getByText('Created at'));
      expect(
        document.querySelector(selectedValueSelector('Created at')),
      ).toBeInTheDocument();
    }
  },
);

test.each([
  'new select',
  'new timegrain',
  'new timecolumn',
  'saved select',
  'moved select',
  'removed select',
  'cleared select',
])('OAuth authorization respects the %s filter state', async scenario => {
  const registry = getErrorMessageComponentRegistry();
  registry.registerValue(ErrorTypeEnum.OAUTH2_REDIRECT, OAuth2RedirectMessage);
  try {
    const saved = scenario === 'saved select';
    const moved = scenario === 'moved select';
    const filter = {
      ...tabsWithFilters.result.native_filters.all[0],
      ...(saved && { id: 'NATIVE_FILTER-abc123', name: 'Country' }),
      filterType:
        scenario === 'new timegrain'
          ? 'filter_timegrain'
          : scenario === 'new timecolumn'
            ? 'filter_timecolumn'
            : 'filter_select',
      adhoc_filters: [
        { expressionType: 'SQL', sqlExpression: 'country IS NOT NULL' },
      ],
    };
    const filters = moved
      ? [tabsWithFilters.result.native_filters.all[1], filter]
      : [filter];
    fetchMock.removeRoute(tabsEndpoint);
    fetchMock.get(
      tabsEndpoint,
      {
        result: {
          ...tabsWithFilters.result,
          native_filters: { all: filters, TAB_1: filters },
        },
      },
      { name: tabsEndpoint },
    );
    let resolveRetry!: (response: {
      json: { result: { data: Record<string, string | number>[] }[] };
    }) => void;
    const retryRequest = new Promise<{
      json: { result: { data: Record<string, string | number>[] }[] };
    }>(resolve => {
      resolveRetry = resolve;
    });
    if (moved) {
      mockGetChartDataRequest.mockResolvedValueOnce({
        json: { result: [{ data: [{ city: 'London' }] }] },
      });
    }
    mockGetChartDataRequest
      .mockRejectedValueOnce(
        new Response(
          JSON.stringify({
            errors: [
              {
                error_type: ErrorTypeEnum.OAUTH2_REDIRECT,
                message: 'Authorization required',
                level: 'warning',
                extra: {
                  url: 'https://example.com/oauth',
                  tab_id: 'filter-oauth',
                },
              },
            ],
          }),
          { status: 401 },
        ),
      )
      .mockReturnValueOnce(retryRequest);
    render(
      <AlertReportModal
        {...generateMockedProps(true, true)}
        {...(saved && { alert: { ...validAlert, id: 3 } })}
      />,
      {
        useRedux: true,
        initialState: {
          sqlLab: { queries: {}, queryEditors: [], tabHistory: [] },
        },
      },
    );
    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);
    if (!saved) {
      let filterSelect = screen.getByRole('combobox', {
        name: /select filter/i,
      });
      await waitFor(() => expect(filterSelect).toBeEnabled());
      if (moved) {
        fireEvent.mouseDown(filterSelect);
        await userEvent.click(await screen.findByText('City Filter'));
        await waitFor(() =>
          expect(
            screen.getByRole('combobox', { name: /select value/i }),
          ).toBeEnabled(),
        );
        await userEvent.click(
          screen.getByText(/apply another dashboard filter/i),
        );
        [, filterSelect] = screen.getAllByRole('combobox', {
          name: /select filter/i,
        });
      }
      fireEvent.mouseDown(filterSelect);
      const dropdowns = document.querySelectorAll('.ant-select-dropdown');
      await userEvent.click(
        await within(dropdowns[dropdowns.length - 1] as HTMLElement).findByText(
          'Country Filter',
        ),
      );
    }
    expect(await screen.findByText('Authorization needed')).toBeInTheDocument();
    if (moved) {
      fireEvent.click(document.querySelectorAll('.filters-trashcan')[0]);
      expect(screen.getByText('Authorization needed')).toBeInTheDocument();
    }
    expect(
      screen.queryByRole('combobox', { name: /select value/i }),
    ).not.toBeInTheDocument();
    const notifyAuthorization = (tabId: string) => {
      fireEvent(
        window,
        new StorageEvent('storage', {
          key: 'oauth2_auth_complete',
          newValue: JSON.stringify({ tabId }),
        }),
      );
    };
    const initialRequests = moved ? 2 : 1;
    expect(
      mockGetChartDataRequest.mock.calls[initialRequests - 1][0].formData
        .adhoc_filters,
    ).toEqual(filter.adhoc_filters);
    if (scenario === 'removed select' || scenario === 'cleared select') {
      if (scenario === 'removed select') {
        fireEvent.click(document.querySelectorAll('.filters-trashcan')[0]);
      } else {
        const filterSelect = screen.getByRole('combobox', {
          name: /select filter/i,
        });
        await userEvent.click(
          filterSelect
            .closest('.ant-select')!
            .querySelector('.ant-select-clear [aria-label="close-circle"]')!,
        );
      }
      expect(
        screen.queryByText('Authorization needed'),
      ).not.toBeInTheDocument();
      notifyAuthorization('filter-oauth');
      expect(mockGetChartDataRequest).toHaveBeenCalledTimes(initialRequests);
      return;
    }
    notifyAuthorization('another-filter');
    expect(mockGetChartDataRequest).toHaveBeenCalledTimes(initialRequests);
    notifyAuthorization('filter-oauth');
    await waitFor(() =>
      expect(mockGetChartDataRequest).toHaveBeenCalledTimes(
        initialRequests + 1,
      ),
    );
    expect(mockGetChartDataRequest.mock.calls[initialRequests]).toEqual(
      mockGetChartDataRequest.mock.calls[initialRequests - 1],
    );
    expect(
      mockGetChartDataRequest.mock.calls[initialRequests][0].formData
        .adhoc_filters,
    ).toEqual(filter.adhoc_filters);
    expect(screen.queryByText('Authorization needed')).not.toBeInTheDocument();
    const valueSelect = screen.getByRole('combobox', {
      name: /select value/i,
    });
    expect(valueSelect).toBeDisabled();
    expect(
      valueSelect.closest('.ant-select')!.querySelector('[aria-busy="true"]'),
    ).toBeInTheDocument();
    notifyAuthorization('filter-oauth');
    expect(mockGetChartDataRequest).toHaveBeenCalledTimes(initialRequests + 1);
    await act(async () => {
      resolveRetry({
        json: {
          result: [
            {
              data:
                scenario === 'new timegrain'
                  ? [{ duration: 'P1D', name: 'Day' }]
                  : scenario === 'new timecolumn'
                    ? [
                        {
                          dtype: 2,
                          column_name: 'created_at',
                          verbose_name: 'Created at',
                        },
                        {
                          dtype: 1,
                          column_name: 'country',
                          verbose_name: 'Country text',
                        },
                        { dtype: 2, column_name: 'updated_at' },
                      ]
                    : [{ country: 'USA' }, { country: 'Canada' }],
            },
          ],
        },
      });
      await retryRequest;
    });
    await waitFor(() => expect(valueSelect).toBeEnabled());
    if (saved) expect(screen.getByText('USA')).toBeInTheDocument();
    fireEvent.mouseDown(valueSelect);
    const option = await screen.findByText(
      scenario === 'new timegrain'
        ? 'Day'
        : scenario === 'new timecolumn'
          ? 'Created at'
          : 'Canada',
    );
    if (scenario === 'new timecolumn') {
      expect(screen.getByText('updated_at')).toBeInTheDocument();
      expect(screen.queryByText('Country text')).not.toBeInTheDocument();
    }
    await userEvent.click(option);
    expect(screen.queryByText('Cannot load filter')).not.toBeInTheDocument();
    expect(screen.queryByText('Authorization needed')).not.toBeInTheDocument();
  } finally {
    registry.remove(ErrorTypeEnum.OAUTH2_REDIRECT);
  }
});

test('registered timeout errors for filter options cannot be dismissed', async () => {
  const registry = getErrorMessageComponentRegistry();
  registry.registerValue(
    ErrorTypeEnum.FRONTEND_TIMEOUT_ERROR,
    TimeoutErrorMessage,
  );
  try {
    fetchMock.removeRoute(tabsEndpoint);
    fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });
    mockGetChartDataRequest.mockRejectedValueOnce(
      Object.assign(new Error('Request timed out'), {
        statusText: 'timeout',
        timeout: 30_000,
      }),
    );

    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      useRedux: true,
    });
    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);
    const filterSelect = screen.getByRole('combobox', {
      name: /select filter/i,
    });
    await waitFor(() => expect(filterSelect).toBeEnabled());
    fireEvent.mouseDown(filterSelect);
    await userEvent.click(await screen.findByText('Country Filter'));

    const timeoutTitle = await screen.findByText('Timeout error');
    const timeoutAlert = timeoutTitle.closest('.ant-alert');
    expect(timeoutAlert).toBeInTheDocument();
    expect(
      within(timeoutAlert as HTMLElement).queryByRole('button', {
        name: /close/i,
      }),
    ).not.toBeInTheDocument();
    expect(timeoutTitle).toBeInTheDocument();
  } finally {
    registry.remove(ErrorTypeEnum.FRONTEND_TIMEOUT_ERROR);
  }
});

test('filter_range request failure keeps both manual inputs editable', async () => {
  fetchMock.get(
    'glob:*/api/v1/report/97',
    {
      result: {
        ...generateMockPayload(true),
        id: 97,
        type: 'Report',
        extra: { dashboard: {} },
      },
    },
    { name: 'get-range-report' },
  );
  fetchMock.put(
    'glob:*/api/v1/report/97',
    { id: 97, result: {} },
    { name: 'put-range-report' },
  );
  const rangeFilter = {
    ...tabsWithFilters.result.native_filters.all[0],
    filterType: 'filter_range',
  };
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    {
      result: {
        ...tabsWithFilters.result,
        native_filters: {
          all: [rangeFilter],
          TAB_1: [rangeFilter],
          TAB_2: [rangeFilter],
        },
      },
    },
    { name: tabsEndpoint },
  );
  let rejectRequest!: (error: Error) => void;
  const optionsRequest = new Promise<{
    json: { result: { data: { country: string }[] }[] };
  }>((_, reject) => {
    rejectRequest = reject;
  });
  mockGetChartDataRequest.mockReturnValueOnce(optionsRequest);

  render(
    <AlertReportModal
      {...generateMockedProps(true, true)}
      alert={{ ...validAlert, id: 97 }}
    />,
    {
      useRedux: true,
    },
  );
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  const filterSelect = screen.getByRole('combobox', {
    name: /select filter/i,
  });
  await waitFor(() => expect(filterSelect).toBeEnabled());
  fireEvent.mouseDown(filterSelect);
  await userEvent.click(await screen.findByText('Country Filter'));
  await waitFor(() => expect(mockGetChartDataRequest).toHaveBeenCalledTimes(1));

  await act(async () => {
    rejectRequest(new Error('Failed to load range options'));
    await optionsRequest.catch(() => {});
    await Promise.resolve();
  });

  const rangeInputs = document.querySelectorAll(
    '.inline-container .ant-input-number-input',
  );
  expect(rangeInputs).toHaveLength(2);
  rangeInputs.forEach(input => expect(input).toBeEnabled());
  expect(screen.queryByText('Cannot load filter')).not.toBeInTheDocument();
  await userEvent.type(rangeInputs[0] as HTMLElement, '10');
  await userEvent.type(rangeInputs[1] as HTMLElement, '20');
  fireEvent.blur(rangeInputs[1]);
  expect(rangeInputs[0]).toHaveValue('10');
  expect(rangeInputs[1]).toHaveValue('20');
  const save = screen.getByRole('button', { name: /save/i });
  await waitFor(() => expect(save).toBeEnabled());
  await userEvent.click(save);
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('put-range-report')).toHaveLength(1),
  );
  const body = JSON.parse(
    fetchMock.callHistory.calls('put-range-report')[0].options.body as string,
  );
  expect(body.extra.dashboard.nativeFilters).toEqual([
    expect.objectContaining({
      nativeFilterId: rangeFilter.id,
      filterValues: [10, 20],
    }),
  ]);
});

test.each(['new', 'saved'])(
  '%s manual time filter edits and submits without fetching options',
  async mode => {
    const timeFilter = {
      ...tabsWithFilters.result.native_filters.all[0],
      filterType: 'filter_time',
    };
    const reportEndpoint = 'glob:*/api/v1/report/98';
    fetchMock.removeRoute(tabsEndpoint);
    fetchMock.get(
      tabsEndpoint,
      {
        result: {
          ...tabsWithFilters.result,
          native_filters: { all: [timeFilter], TAB_1: [timeFilter] },
        },
      },
      { name: tabsEndpoint },
    );
    fetchMock.get(
      reportEndpoint,
      {
        result: {
          ...generateMockPayload(true),
          id: 98,
          type: 'Report',
          extra: {
            dashboard: {
              nativeFilters:
                mode === 'saved'
                  ? [
                      {
                        nativeFilterId: timeFilter.id,
                        filterType: 'filter_time',
                        filterName: timeFilter.name,
                        columnName: timeFilter.name,
                        filterValues: ['Last week'],
                      },
                    ]
                  : [],
            },
          },
        },
      },
      { name: 'get-time-filter-report' },
    );
    fetchMock.put(
      reportEndpoint,
      { id: 98, result: {} },
      { name: 'put-time-filter-report' },
    );
    fetchMock.get(
      'glob:*/api/v1/time_range/*',
      {
        result: [
          { since: '2026-01-01T00:00:00', until: '2026-02-01T00:00:00' },
        ],
      },
      { name: 'time-filter-preview' },
    );
    fetchMock.get(
      'glob:*/api/v1/dashboard/1/time_range_limits/',
      dashboardLimits([], null),
      { name: 'time-filter-no-limits' },
    );
    try {
      render(
        <AlertReportModal
          {...generateMockedProps(true, true)}
          alert={{ ...validAlert, id: 98 }}
        />,
        { useRedux: true },
      );
      await userEvent.click(screen.getByTestId('contents-panel'));
      await screen.findByText(/test dashboard/i);
      if (mode === 'new') {
        await userEvent.click(
          await screen.findByText(/apply another dashboard filter/i),
        );
      }
      const filterSelect = await screen.findByRole('combobox', {
        name: /select filter/i,
      });
      await waitFor(() => expect(filterSelect).toBeEnabled());
      if (mode === 'new') {
        fireEvent.mouseDown(filterSelect);
        await userEvent.click(await screen.findByText('Country Filter'));
      }
      await userEvent.click(
        await screen.findByText(mode === 'saved' ? 'Last week' : 'No filter'),
      );
      if (mode === 'new') {
        fireEvent.mouseDown(
          screen.getByRole('combobox', { name: /range type/i }),
        );
        await userEvent.click(await screen.findByText('Last'));
      }
      await userEvent.click(await screen.findByLabelText('Last month'));
      await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
      expect(screen.getByText('Last month')).toBeInTheDocument();
      expect(mockGetChartDataRequest).not.toHaveBeenCalled();
      expect(screen.queryByText('Cannot load filter')).not.toBeInTheDocument();
      const save = screen.getByRole('button', { name: /save/i });
      await waitFor(() => expect(save).toBeEnabled());
      await userEvent.click(save);
      await waitFor(() =>
        expect(
          fetchMock.callHistory.calls('put-time-filter-report'),
        ).toHaveLength(1),
      );
      const body = JSON.parse(
        fetchMock.callHistory.calls('put-time-filter-report')[0].options
          .body as string,
      );
      expect(body.extra.dashboard.nativeFilters).toEqual([
        expect.objectContaining({
          nativeFilterId: timeFilter.id,
          filterType: 'filter_time',
          filterValues: ['Last month'],
        }),
      ]);
    } finally {
      fetchMock.removeRoute('get-time-filter-report');
      fetchMock.removeRoute('put-time-filter-report');
      fetchMock.removeRoute('time-filter-preview');
      fetchMock.removeRoute('time-filter-no-limits');
    }
  },
);

test.each(['success', 'failure'])(
  'saved report filters show loading until option request %s',
  async outcome => {
    const savedFilter = {
      ...tabsWithFilters.result.native_filters.all[0],
      id: 'NATIVE_FILTER-abc123',
      name: 'Country',
    };
    fetchMock.removeRoute(tabsEndpoint);
    fetchMock.get(
      tabsEndpoint,
      {
        result: {
          ...tabsWithFilters.result,
          native_filters: { all: [savedFilter], TAB_1: [savedFilter] },
        },
      },
      { name: tabsEndpoint },
    );
    let resolveRequest!: (response: {
      json: { result: { data: { country: string }[] }[] };
    }) => void;
    let rejectRequest!: (error: Error) => void;
    const request = new Promise<{
      json: { result: { data: { country: string }[] }[] };
    }>((resolve, reject) => {
      resolveRequest = resolve;
      rejectRequest = reject;
    });
    mockGetChartDataRequest.mockReturnValueOnce(request);
    const store = createStore({}, reducerIndex);
    render(
      <AlertReportModal
        {...generateMockedProps(true, true)}
        alert={{ ...validAlert, id: 3 }}
      />,
      { store },
    );
    await userEvent.click(screen.getByTestId('contents-panel'));
    await waitFor(() =>
      expect(mockGetChartDataRequest).toHaveBeenCalledTimes(1),
    );
    const valueSelect = screen.getByRole('combobox', { name: /select value/i });
    expect(valueSelect).toBeDisabled();
    expect(
      valueSelect.closest('.ant-select')!.querySelector('[aria-busy="true"]'),
    ).toBeInTheDocument();
    await act(async () => {
      if (outcome === 'success') {
        resolveRequest({
          json: {
            result: [{ data: [{ country: 'USA' }, { country: 'Canada' }] }],
          },
        });
      } else {
        rejectRequest(new Error('Failed to load'));
      }
      await request.catch(() => {});
    });
    expect(
      document.querySelector('[aria-busy="true"]'),
    ).not.toBeInTheDocument();
    if (outcome === 'success') {
      expect(valueSelect).toBeEnabled();
      expect(
        (store.getState() as Record<string, unknown>).messageToasts,
      ).toHaveLength(0);
      expect(screen.getByText('USA')).toBeInTheDocument();
      fireEvent.mouseDown(valueSelect);
      expect(await screen.findByText('Canada')).toBeInTheDocument();
    } else {
      expect(
        screen.queryByRole('combobox', { name: /select value/i }),
      ).not.toBeInTheDocument();
      expect(await screen.findByText('Cannot load filter')).toBeInTheDocument();
      expect(
        (store.getState() as Record<string, unknown>).messageToasts,
      ).toHaveLength(0);
    }
  },
);

const setupAnchorMocks = (
  nativeFilters: Record<string, unknown>,
  anchor = 'TAB-abc',
  tabsOverride?: {
    all_tabs: Record<string, string>;
    tab_tree: { title: string; value: string }[];
  },
  activeTabs?: string[],
) => {
  const payloadWithAnchor = {
    ...generateMockPayload(true),
    extra: {
      dashboard: activeTabs ? { anchor, activeTabs } : { anchor },
    },
  };

  const defaultTabs = {
    all_tabs: { [anchor]: `Tab ${anchor}` },
    tab_tree: [{ title: `Tab ${anchor}`, value: anchor }],
  };
  const tabs = tabsOverride ?? defaultTabs;

  // Clear call history so waitFor assertions don't match calls from prior tests.
  fetchMock.clearHistory();

  // Only replace the named routes that need anchor-specific overrides;
  // unnamed related-endpoint routes (editors, database, etc.) stay intact.
  fetchMock.removeRoute(FETCH_DASHBOARD_ENDPOINT);
  fetchMock.removeRoute(FETCH_CHART_ENDPOINT);
  fetchMock.removeRoute(tabsEndpoint);

  fetchMock.get(
    FETCH_DASHBOARD_ENDPOINT,
    { result: payloadWithAnchor },
    { name: FETCH_DASHBOARD_ENDPOINT },
  );
  fetchMock.get(
    FETCH_CHART_ENDPOINT,
    { result: generateMockPayload(false) },
    { name: FETCH_CHART_ENDPOINT },
  );
  fetchMock.get(
    tabsEndpoint,
    {
      result: {
        ...tabs,
        native_filters: nativeFilters,
      },
    },
    { name: tabsEndpoint },
  );
};

const restoreAnchorMocks = () => {
  fetchMock.removeRoute(FETCH_DASHBOARD_ENDPOINT);
  fetchMock.get(
    FETCH_DASHBOARD_ENDPOINT,
    { result: generateMockPayload(true) },
    { name: FETCH_DASHBOARD_ENDPOINT },
  );
  fetchMock.removeRoute(FETCH_CHART_ENDPOINT);
  fetchMock.get(
    FETCH_CHART_ENDPOINT,
    { result: generateMockPayload(false) },
    { name: FETCH_CHART_ENDPOINT },
  );
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    { result: { all_tabs: {}, tab_tree: [] } },
    { name: tabsEndpoint },
  );
};

test('no error toast when anchor tab has no scoped native filters', async () => {
  setupAnchorMocks({
    all: [
      {
        id: 'NATIVE_FILTER-1',
        name: 'Filter 1',
        filterType: 'filter_select',
        targets: [{ column: { name: 'col' } }],
        adhoc_filters: [],
      },
    ],
  });

  const store = createStore({}, reducerIndex);

  try {
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      store,
    });

    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);

    await waitFor(() => {
      expect(
        fetchMock.callHistory
          .calls()
          .some(c => c.url.includes('/dashboard/1/tabs')),
      ).toBe(true);
    });

    const toasts = (store.getState() as Record<string, unknown>)
      .messageToasts as { text: string }[];
    expect(
      toasts.some(
        (toast: { text: string }) =>
          toast.text === 'There was an error retrieving dashboard tabs.',
      ),
    ).toBe(false);
  } finally {
    restoreAnchorMocks();
  }
});

test('no error toast when anchor tab set and dashboard has zero native filters', async () => {
  setupAnchorMocks({});

  const store = createStore({}, reducerIndex);

  try {
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      store,
    });

    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);

    await waitFor(() => {
      expect(
        fetchMock.callHistory
          .calls()
          .some(c => c.url.includes('/dashboard/1/tabs')),
      ).toBe(true);
    });

    const toasts = (store.getState() as Record<string, unknown>)
      .messageToasts as { text: string }[];
    expect(
      toasts.some(
        (toast: { text: string }) =>
          toast.text === 'There was an error retrieving dashboard tabs.',
      ),
    ).toBe(false);
  } finally {
    restoreAnchorMocks();
  }
});

test('stale JSON array anchor is cleared without crash or toast', async () => {
  const staleAnchor = JSON.stringify(['TAB-abc', 'TAB-missing']);
  setupAnchorMocks(
    {
      all: [
        {
          id: 'NATIVE_FILTER-1',
          name: 'Filter 1',
          filterType: 'filter_select',
          targets: [{ column: { name: 'col' } }],
          adhoc_filters: [],
        },
      ],
    },
    staleAnchor,
    {
      all_tabs: { 'TAB-abc': 'Tab ABC' },
      tab_tree: [{ title: 'Tab ABC', value: 'TAB-abc' }],
    },
  );

  const store = createStore({}, reducerIndex);

  try {
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      store,
    });

    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);

    // Wait for the tabs useEffect to process the stale anchor
    await waitFor(() => {
      expect(
        fetchMock.callHistory
          .calls()
          .some(c => c.url.includes('/dashboard/1/tabs')),
      ).toBe(true);
    });

    // Wait for the anchor state to be cleared. The .then() callback calls
    // updateAnchorState(undefined) after finding that not all elements in
    // the JSON array anchor are valid tabs. When the anchor is cleared,
    // the tab selector shows its placeholder text instead of a selected value.
    await waitFor(
      () => {
        expect(screen.getByText(/select a tab/i)).toBeInTheDocument();
      },
      { timeout: 10000 },
    );

    // No error toast dispatched (the .then() handler ran without crashing)
    const toasts = (store.getState() as Record<string, unknown>)
      .messageToasts as { text: string }[];
    expect(
      toasts.some(
        (toast: { text: string }) =>
          toast.text === 'There was an error retrieving dashboard tabs.',
      ),
    ).toBe(false);

    // Verify anchor was cleared at the payload level: trigger save and
    // inspect the PUT body to confirm extra.dashboard.anchor is undefined
    const updateEndpoint = 'glob:*/api/v1/report/1';
    fetchMock.put(
      updateEndpoint,
      { id: 1, result: {} },
      { name: 'put-report-1' },
    );

    const saveButton = screen.getByRole('button', { name: /save/i });
    expect(saveButton).not.toBeDisabled();
    await userEvent.click(saveButton);

    await waitFor(() => {
      const putCalls = fetchMock.callHistory
        .calls()
        .filter(
          c => c.url.includes('/api/v1/report/') && c.options?.method === 'put',
        );
      expect(putCalls).toHaveLength(1);
    });

    const putCall = fetchMock.callHistory
      .calls()
      .find(
        c => c.url.includes('/api/v1/report/') && c.options?.method === 'put',
      );
    const body = JSON.parse(putCall!.options?.body as string);
    expect(body.extra.dashboard.anchor).toBeUndefined();
  } finally {
    fetchMock.removeRoute('put-report-1');
    restoreAnchorMocks();
  }
});

test('deleted anchor tab is explained instead of silently cleared', async () => {
  const staleAnchor = JSON.stringify(['TAB-abc', 'TAB-missing']);
  setupAnchorMocks({}, staleAnchor, {
    all_tabs: { 'TAB-abc': 'Tab ABC' },
    tab_tree: [{ title: 'Tab ABC', value: 'TAB-abc' }],
  });

  const store = createStore({}, reducerIndex);

  try {
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      store,
    });

    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);

    await waitFor(
      () => {
        const toasts = (store.getState() as Record<string, unknown>)
          .messageToasts as { text: string }[];
        expect(
          toasts.some((toast: { text: string }) =>
            toast.text.includes('no longer exists'),
          ),
        ).toBe(true);
      },
      { timeout: 10000 },
    );
  } finally {
    restoreAnchorMocks();
  }
});

test('tabs API failure shows danger toast via Redux store', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, 500, { name: tabsEndpoint });

  const store = createStore({}, reducerIndex);

  try {
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      store,
    });

    await userEvent.click(screen.getByTestId('contents-panel'));

    await waitFor(() => {
      const toasts = (store.getState() as Record<string, unknown>)
        .messageToasts as { text: string }[];
      expect(
        toasts.some(
          (toast: { text: string }) =>
            toast.text === 'There was an error retrieving dashboard tabs.',
        ),
      ).toBe(true);
    });
  } finally {
    fetchMock.removeRoute(tabsEndpoint);
    fetchMock.get(
      tabsEndpoint,
      { result: { all_tabs: {}, tab_tree: [] } },
      { name: tabsEndpoint },
    );
  }
});

test('null all_tabs does not crash or show error toast', async () => {
  setupAnchorMocks({
    all: [
      {
        id: 'NATIVE_FILTER-1',
        name: 'Filter 1',
        filterType: 'filter_select',
        targets: [{ column: { name: 'col' } }],
        adhoc_filters: [],
      },
    ],
  });

  // Override tabs endpoint with null all_tabs
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    {
      result: {
        all_tabs: null,
        tab_tree: [{ title: 'Tab ABC', value: 'TAB-abc' }],
        native_filters: {
          all: [
            {
              id: 'NATIVE_FILTER-1',
              name: 'Filter 1',
              filterType: 'filter_select',
              targets: [{ column: { name: 'col' } }],
              adhoc_filters: [],
            },
          ],
        },
      },
    },
    { name: tabsEndpoint },
  );

  const store = createStore({}, reducerIndex);

  try {
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      store,
    });

    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);

    // Wait for tabs useEffect to complete
    await waitFor(() => {
      expect(
        fetchMock.callHistory
          .calls()
          .some(c => c.url.includes('/dashboard/1/tabs')),
      ).toBe(true);
    });

    // No error toast dispatched
    const toasts = (store.getState() as Record<string, unknown>)
      .messageToasts as { text: string }[];
    expect(
      toasts.some(
        (toast: { text: string }) =>
          toast.text === 'There was an error retrieving dashboard tabs.',
      ),
    ).toBe(false);

    // Component remains interactive
    expect(
      screen.getByRole('combobox', { name: /select filter/i }),
    ).toBeInTheDocument();
  } finally {
    restoreAnchorMocks();
  }
});

test('missing native_filters in tabs response does not crash or show error toast', async () => {
  setupAnchorMocks({});

  // Override tabs endpoint with no native_filters key
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    {
      result: {
        all_tabs: { 'TAB-abc': 'Tab ABC' },
        tab_tree: [{ title: 'Tab ABC', value: 'TAB-abc' }],
      },
    },
    { name: tabsEndpoint },
  );

  const store = createStore({}, reducerIndex);

  try {
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      store,
    });

    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);

    // Wait for tabs useEffect to complete
    await waitFor(() => {
      expect(
        fetchMock.callHistory
          .calls()
          .some(c => c.url.includes('/dashboard/1/tabs')),
      ).toBe(true);
    });

    // No error toast dispatched
    const toasts = (store.getState() as Record<string, unknown>)
      .messageToasts as { text: string }[];
    expect(
      toasts.some(
        (toast: { text: string }) =>
          toast.text === 'There was an error retrieving dashboard tabs.',
      ),
    ).toBe(false);
  } finally {
    restoreAnchorMocks();
  }
});

test('anchor tab with scoped filters loads filter options correctly', async () => {
  // Use JSON-parseable non-array anchor to exercise the scoped filter
  // code path at line 1108 (JSON.parse('42') → 42, not an array)
  setupAnchorMocks(
    {
      all: [
        {
          id: 'NATIVE_FILTER-1',
          name: 'Global Filter',
          filterType: 'filter_select',
          targets: [{ column: { name: 'col' } }],
          adhoc_filters: [],
        },
      ],
      '42': [
        {
          id: 'NATIVE_FILTER-2',
          name: 'Tab Scoped Filter',
          filterType: 'filter_select',
          targets: [{ column: { name: 'col2' } }],
          adhoc_filters: [],
        },
      ],
    },
    '42',
  );

  const store = createStore({}, reducerIndex);

  try {
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      store,
    });

    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);

    // Wait for the tabs fetch to complete so filter options are populated
    await waitFor(
      () => {
        expect(
          fetchMock.callHistory
            .calls()
            .some(c => c.url.includes('/dashboard/1/tabs')),
        ).toBe(true);
      },
      { timeout: 5000 },
    );

    const filterDropdown = screen.getByRole('combobox', {
      name: /select filter/i,
    });
    // Use waitFor with mouseDown retry — the dropdown may not open or
    // populate on the first attempt if the .then() callback hasn't
    // finished setting filter options yet.
    await waitFor(
      () => {
        fireEvent.mouseDown(filterDropdown);
        expect(
          screen.getByRole('option', { name: /Tab Scoped Filter/ }),
        ).toBeInTheDocument();
      },
      { timeout: 10000 },
    );

    const toasts = (store.getState() as Record<string, unknown>)
      .messageToasts as { text: string }[];
    expect(
      toasts.some(
        (toast: { text: string }) =>
          toast.text === 'There was an error retrieving dashboard tabs.',
      ),
    ).toBe(false);
  } finally {
    restoreAnchorMocks();
  }
});

test('edit mode shows friendly filter names instead of raw IDs', async () => {
  const props = generateMockedProps(true, true);
  const editProps = {
    ...props,
    alert: { ...validAlert, id: 3 },
  };

  render(<AlertReportModal {...editProps} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));

  await waitFor(() => {
    const selectionItem = document.querySelector(
      selectedValueSelector('Country'),
    );
    expect(selectionItem).toBeInTheDocument();
  });

  expect(
    document.querySelector(selectedValueSelector('NATIVE_FILTER-abc123')),
  ).not.toBeInTheDocument();
});

test('edit mode falls back to raw ID when filterName is missing', async () => {
  const props = generateMockedProps(true, true);
  const editProps = {
    ...props,
    alert: { ...validAlert, id: 4 },
  };

  render(<AlertReportModal {...editProps} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));

  await waitFor(() => {
    const selectionItem = document.querySelector(
      selectedValueSelector('NATIVE_FILTER-xyz789'),
    );
    expect(selectionItem).toBeInTheDocument();
  });
});

test('tabs metadata overwrites seeded filter options', async () => {
  const chartDataEndpoint = 'glob:*/api/v1/chart/data*';

  // Deferred promise to control when the tabs response resolves
  let resolveTabsResponse!: (value: unknown) => void;
  const deferredTabs = new Promise(resolve => {
    resolveTabsResponse = resolve;
  });

  const tabsResult = {
    result: {
      all_tabs: { tab1: 'Tab 1' },
      tab_tree: [{ title: 'Tab 1', value: 'tab1' }],
      native_filters: {
        all: [
          {
            id: 'NATIVE_FILTER-abc123',
            name: 'Country (All Filters)',
            filterType: 'filter_select',
            targets: [{ column: { name: 'country' }, datasetId: 1 }],
            adhoc_filters: [],
          },
        ],
        tab1: [],
      },
    },
  };

  // Replace only the tabs route with a deferred version
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, () => deferredTabs.then(() => tabsResult), {
    name: 'deferred-tabs',
  });
  fetchMock.post(
    chartDataEndpoint,
    { result: [{ data: [] }] },
    {
      name: 'overwrite-chart-data',
    },
  );

  const props = generateMockedProps(true, true);
  const editProps = {
    ...props,
    alert: { ...validAlert, id: 5 },
  };

  render(<AlertReportModal {...editProps} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));

  // Seeded label from saved data appears before tabs respond
  const filterSelect = screen.getByRole('combobox', {
    name: /select filter/i,
  });
  const selectContainer = filterSelect.closest('.ant-select') as HTMLElement;
  await waitFor(() => {
    expect(within(selectContainer).getByTitle('Country')).toBeInTheDocument();
  });

  // Resolve the deferred tabs response
  await act(async () => {
    resolveTabsResponse(undefined);
  });

  // Tabs metadata overwrites the seeded label
  await waitFor(() => {
    expect(
      within(selectContainer).getByTitle('Country (All Filters)'),
    ).toBeInTheDocument();
  });
  expect(
    within(selectContainer).queryByTitle('Country'),
  ).not.toBeInTheDocument();
});

// A filter the report still stores after it was deleted from the dashboard.
// It was the dashboard's only one, so the endpoint sends no filters at all --
// not an empty ``all``.
const deletedFilterTabs = {
  result: {
    all_tabs: { TAB_1: 'Tab 1' },
    tab_tree: [{ title: 'Tab 1', value: 'TAB_1' }],
    native_filters: {},
  },
};

test('a filter deleted from the dashboard keeps its saved name in the row', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, deletedFilterTabs, { name: tabsEndpoint });

  const props = generateMockedProps(true, true);
  render(<AlertReportModal {...props} alert={{ ...validAlert, id: 3 }} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));

  await waitFor(() => {
    expect(
      document.querySelector(selectedValueSelector('Country (deleted)')),
    ).toBeInTheDocument();
  });
  // The raw id is what the row showed before, with nothing to explain it.
  expect(
    document.querySelector(selectedValueSelector('NATIVE_FILTER-abc123')),
  ).not.toBeInTheDocument();
});

test('a filter deleted from the dashboard is explained, naming the filter', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, deletedFilterTabs, { name: tabsEndpoint });

  const store = createStore({}, reducerIndex);
  const props = generateMockedProps(true, true);
  render(<AlertReportModal {...props} alert={{ ...validAlert, id: 3 }} />, {
    store,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));

  await waitFor(() => {
    const toasts = (store.getState() as Record<string, unknown>)
      .messageToasts as { text: string }[];
    expect(
      toasts.some(
        toast =>
          toast.text.includes('Country') &&
          toast.text.includes('no longer exists'),
      ),
    ).toBe(true);
  });
});

test('a filter the dashboard still has is not called deleted', async () => {
  // The options a row is offered are scoped to the selected tab, so a filter
  // missing from them is not necessarily gone from the dashboard.
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    {
      result: {
        all_tabs: { TAB_1: 'Tab 1' },
        tab_tree: [{ title: 'Tab 1', value: 'TAB_1' }],
        native_filters: {
          all: [
            {
              id: 'NATIVE_FILTER-abc123',
              name: 'Country',
              filterType: 'filter_select',
              targets: [{ column: { name: 'country' }, datasetId: 1 }],
              adhoc_filters: [],
            },
          ],
          TAB_1: [],
        },
      },
    },
    { name: tabsEndpoint },
  );

  const store = createStore({}, reducerIndex);
  const props = generateMockedProps(true, true);
  render(<AlertReportModal {...props} alert={{ ...validAlert, id: 3 }} />, {
    store,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  await waitFor(() => {
    expect(
      document.querySelector(selectedValueSelector('Country')),
    ).toBeInTheDocument();
  });
  const toasts = (store.getState() as Record<string, unknown>)
    .messageToasts as { text: string }[];
  expect(toasts.some(toast => toast.text.includes('no longer exists'))).toBe(
    false,
  );
});

const semanticViewFilter = {
  id: 'NATIVE_FILTER-abc123',
  name: 'Semantic Country',
  filterType: 'filter_select',
  targets: [
    {
      column: { name: 'country' },
      datasetId: 1,
      datasourceType: 'semantic_view',
    },
  ],
  adhoc_filters: [],
};

test('semantic view filters are not offered in the report filter picker', async () => {
  mockGetChartDataRequest.mockReset();
  const [datasetFilter] = tabsWithFilters.result.native_filters.all;
  const filters = [datasetFilter, semanticViewFilter];
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    {
      result: {
        ...tabsWithFilters.result,
        native_filters: { all: filters, TAB_1: filters, TAB_2: [] },
      },
    },
    { name: tabsEndpoint },
  );

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  const filterSelect = screen.getByRole('combobox', {
    name: /select filter/i,
  });
  await waitFor(() => expect(filterSelect).toBeEnabled());
  fireEvent.mouseDown(filterSelect);

  expect(await screen.findByText('Country Filter')).toBeInTheDocument();
  expect(screen.queryByText(/Semantic Country/)).not.toBeInTheDocument();
});

test('a saved semantic view filter is labelled read-only and fetches no values', async () => {
  mockGetChartDataRequest.mockReset();
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    {
      result: {
        all_tabs: { tab1: 'Tab 1' },
        tab_tree: [{ title: 'Tab 1', value: 'tab1' }],
        native_filters: { all: [semanticViewFilter], tab1: [] },
      },
    },
    { name: tabsEndpoint },
  );

  render(
    <AlertReportModal
      {...generateMockedProps(true, true)}
      alert={{ ...validAlert, id: 5 }}
    />,
    { useRedux: true },
  );

  await userEvent.click(screen.getByTestId('contents-panel'));
  const filterSelect = screen.getByRole('combobox', {
    name: /select filter/i,
  });
  const selectContainer = filterSelect.closest('.ant-select') as HTMLElement;
  await waitFor(() => {
    expect(
      within(selectContainer).getByTitle(
        'Semantic Country (semantic view, not selectable)',
      ),
    ).toBeInTheDocument();
  });
  expect(mockGetChartDataRequest).not.toHaveBeenCalled();
  fireEvent.mouseDown(filterSelect);
  const option = await screen.findByRole('option', {
    name: 'Semantic Country (semantic view, not selectable)',
  });
  expect(option).toHaveAttribute('aria-disabled', 'true');
});

test('selecting filter triggers chart data request with correct params', async () => {
  mockGetChartDataRequest.mockReset();
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });

  mockGetChartDataRequest.mockResolvedValue({
    json: { result: [{ data: [{ country: 'US' }, { country: 'UK' }] }] },
  });

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  // Wait for filter dropdown to be available
  const filterDropdown = await waitFor(() =>
    screen.getByRole('combobox', { name: /select filter/i }),
  );

  // Select the Country Filter using comboboxSelect pattern
  await comboboxSelect(filterDropdown, 'Country Filter', () =>
    document.querySelector(selectedValueSelector('Country Filter')),
  );

  // getChartDataRequest should have been called for filter values
  await waitFor(() => {
    expect(mockGetChartDataRequest).toHaveBeenCalledTimes(1);
  });

  const [[callArgs]] = mockGetChartDataRequest.mock.calls;
  expect(callArgs.formData.groupby).toEqual(['country']);
  expect(callArgs.formData.datasource).toBe('1__table');

  mockGetChartDataRequest.mockReset();
});

test('selected filter excluded from other row dropdowns', async () => {
  mockGetChartDataRequest.mockReset();
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });

  mockGetChartDataRequest.mockResolvedValue({
    json: { result: [{ data: [{ country: 'US' }] }] },
  });

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  // Wait for tabs endpoint to complete so filter options are populated
  await waitFor(
    () => {
      expect(fetchMock.callHistory.calls(tabsEndpoint).length).toBeGreaterThan(
        0,
      );
    },
    { timeout: 5000 },
  );

  const filterDropdown = await waitFor(() =>
    screen.getByRole('combobox', { name: /select filter/i }),
  );

  // Select Country Filter in row 1
  await comboboxSelect(filterDropdown, 'Country Filter', () =>
    document.querySelector(selectedValueSelector('Country Filter')),
  );

  // Wait for getChartDataRequest to complete AND state update to propagate.
  // The value dropdown becomes non-disabled once optionFilterValues is populated.
  await waitFor(() => {
    expect(mockGetChartDataRequest).toHaveBeenCalled();
  });
  await waitFor(
    () => {
      const valueSelects = screen.queryAllByRole('combobox', {
        name: /select value/i,
      });
      expect(valueSelects.length).toBeGreaterThan(0);
    },
    { timeout: 5000 },
  );

  // Add second filter row
  const addFilterButton = screen.getByText(/apply another dashboard filter/i);
  await userEvent.click(addFilterButton);

  // Wait for second row
  await waitFor(() => {
    expect(
      screen.getAllByRole('combobox', { name: /select filter/i }),
    ).toHaveLength(2);
  });

  // Open filter dropdown in row 2 — use fireEvent.mouseDown because
  // Ant Design Select opens on mouseDown, not click.
  const filterDropdowns = screen.getAllByRole('combobox', {
    name: /select filter/i,
  });
  fireEvent.mouseDown(filterDropdowns[1]);

  // Country Filter should be excluded (dedup), City Filter should remain.
  // Scope to the last dropdown popup to avoid matching selected items in row 1.
  await waitFor(
    () => {
      const dropdowns = document.querySelectorAll('.ant-select-dropdown');
      const lastDropdown = dropdowns[dropdowns.length - 1];
      expect(
        within(lastDropdown as HTMLElement).queryByText('Country Filter'),
      ).not.toBeInTheDocument();
      expect(
        within(lastDropdown as HTMLElement).getByText('City Filter'),
      ).toBeInTheDocument();
    },
    { timeout: 10000 },
  );
}, 60000);

test('invalid CC email blocks submit', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });

  // Wait for validation to fully propagate (fetch → state → validate → enforce)
  await screen.findByText('Edit alert');
  await waitFor(
    () => {
      expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
    },
    { timeout: 5000 },
  );

  // Open notification panel and show CC field
  await userEvent.click(screen.getByTestId('notification-method-panel'));
  const addCcButton = await screen.findByText(/Add CC Recipients/i);
  await userEvent.click(addCcButton);

  // Type invalid email in CC field
  await addAsyncSelectValue(
    /cc recipients/i,
    'not-an-email',
    reportUsersEndpoint,
  );

  // Save should now be disabled due to invalid email format
  await waitFor(() => {
    expect(screen.getByRole('button', { name: /save/i })).toBeDisabled();
  });
});

test('invalid BCC email blocks submit', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });

  // Wait for validation to fully propagate (fetch → state → validate → enforce)
  await screen.findByText('Edit alert');
  await waitFor(
    () => {
      expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
    },
    { timeout: 5000 },
  );

  // Open notification panel and show BCC field
  await userEvent.click(screen.getByTestId('notification-method-panel'));
  const addBccButton = await screen.findByText(/Add BCC Recipients/i);
  await userEvent.click(addBccButton);

  // Type invalid email in BCC field
  await addAsyncSelectValue(
    /bcc recipients/i,
    'not-an-email',
    reportUsersEndpoint,
  );

  // Save should now be disabled due to invalid email format
  await waitFor(() => {
    expect(screen.getByRole('button', { name: /save/i })).toBeDisabled();
  });
});

test('CC email on a dotless or IP host does not block submit', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });

  await screen.findByText('Edit alert');
  await waitFor(
    () => {
      expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
    },
    { timeout: 5000 },
  );

  await userEvent.click(screen.getByTestId('notification-method-panel'));
  const addCcButton = await screen.findByText(/Add CC Recipients/i);
  await userEvent.click(addCcButton);

  await addAsyncSelectValue(
    /cc recipients/i,
    'me@localmailserver',
    reportUsersEndpoint,
  );
  await addAsyncSelectValue(
    /cc recipients/i,
    'me@192.168.6.7',
    reportUsersEndpoint,
  );
  expect(await screen.findAllByText('me@localmailserver')).not.toHaveLength(0);
  expect(await screen.findAllByText('me@192.168.6.7')).not.toHaveLength(0);

  await waitFor(() => {
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
  });
});

test('invalid saved anchor is reset on dashboard load', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, tabsWithFilters, { name: tabsEndpoint });

  const props = generateMockedProps(true, true);
  const editProps = {
    ...props,
    alert: { ...validAlert, id: 7 },
  };

  render(<AlertReportModal {...editProps} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);

  // Wait for dashboard tabs to load
  await waitFor(() => {
    expect(fetchMock.callHistory.calls(tabsEndpoint).length).toBeGreaterThan(0);
  });

  // The saved anchor 'TAB_999' is NOT in the dashboard's tabs (TAB_1, TAB_2),
  // so it should be reset to undefined. Tab selector shows placeholder.
  await waitFor(() => {
    expect(screen.getByText(/select a tab/i)).toBeInTheDocument();
  });

  // TAB_999 should NOT appear as a selected value anywhere
  expect(screen.queryAllByTitle('TAB_999')).toHaveLength(0);
});

test('clearing notification recipients disables submit and prevents API call', async () => {
  fetchMock.put(
    'glob:*/api/v1/report/2',
    { id: 2, result: {} },
    { name: 'put-no-recipients' },
  );

  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });

  // Wait for all alert sections to validate.
  await waitFor(() => {
    expect(
      screen.queryAllByRole('img', { name: /check-circle/i }),
    ).toHaveLength(5);
  });

  // Save should be enabled initially
  expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();

  // Open notification panel and clear the recipients field
  await userEvent.click(screen.getByTestId('notification-method-panel'));
  await removeFirstAsyncSelectValue('recipients');

  // Save should be disabled — empty recipients block submission
  await waitFor(() => {
    expect(screen.getByRole('button', { name: /save/i })).toBeDisabled();
  });

  // No PUT was emitted — the disabled button prevented any payload from being sent.
  // This confirms that a payload with empty recipients is never transmitted.
  expect(fetchMock.callHistory.calls('put-no-recipients')).toHaveLength(0);

  fetchMock.removeRoute('put-no-recipients');
});

test('modal reopen resets local state', async () => {
  const props = generateMockedProps(true, false, true);

  const { unmount } = render(<AlertReportModal {...props} />, {
    useRedux: true,
  });

  // Type a name to dirty the form
  const nameInput = screen.getByPlaceholderText(/enter report name/i);
  await userEvent.type(nameInput, 'Temporary Report');
  expect(nameInput).toHaveValue('Temporary Report');

  await userEvent.click(screen.getByRole('button', { name: /cancel/i }));

  // Unmount and remount to simulate reopening
  unmount();
  render(<AlertReportModal {...props} />, { useRedux: true });

  // Fresh mount should have empty name
  await waitFor(() => {
    expect(screen.getByPlaceholderText(/enter report name/i)).toHaveValue('');
  });
});

// ---------- Error Handling Panel ----------

test('renders error handling panel with Enable Retries switch', async () => {
  render(<AlertReportModal {...generateMockedProps(true)} />, {
    useRedux: true,
  });
  const errorHandlingTab = screen.getByText('Error handling');
  expect(errorHandlingTab).toBeInTheDocument();
  await userEvent.click(errorHandlingTab);
  expect(screen.getByText('Enable Retries')).toBeInTheDocument();
});

test.each([false, true])(
  'shows retry options for isReport=%s',
  async isReport => {
    render(<AlertReportModal {...generateMockedProps(isReport)} />, {
      useRedux: true,
    });
    const errorHandlingTab = screen.getByText('Error handling');
    await userEvent.click(errorHandlingTab);

    // Retry options should not be visible initially
    expect(
      screen.queryByText('Maximum Retry Attempts'),
    ).not.toBeInTheDocument();

    // Toggle Enable Retries — the Switch renders as a <button role="switch">
    const switches = screen.getAllByRole('switch');
    const enableRetriesSwitch = switches[switches.length - 1];
    await userEvent.click(enableRetriesSwitch);

    // Retry options should now be visible
    await waitFor(() => {
      expect(screen.getByText('Maximum Retry Attempts')).toBeInTheDocument();
      expect(screen.getByText('Send Failed Reports')).toBeInTheDocument();
      expect(screen.getByText('Failure Notifications')).toBeInTheDocument();
      expect(screen.getByText('Owners')).toBeInTheDocument();
      expect(screen.getByText('Report Recipients')).toBeInTheDocument();
    });
  },
);

test('hides retry options and resets state when Enable Retries is toggled off', async () => {
  render(<AlertReportModal {...generateMockedProps(true)} />, {
    useRedux: true,
  });
  const errorHandlingTab = screen.getByText('Error handling');
  await userEvent.click(errorHandlingTab);

  // Toggle ON
  const switches = screen.getAllByRole('switch');
  const enableRetriesSwitch = switches[switches.length - 1];
  await userEvent.click(enableRetriesSwitch);

  await waitFor(() => {
    expect(screen.getByText('Maximum Retry Attempts')).toBeInTheDocument();
  });

  // Toggle OFF
  await userEvent.click(enableRetriesSwitch);

  // Retry options should be hidden again
  await waitFor(() => {
    expect(
      screen.queryByText('Maximum Retry Attempts'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Send Failed Reports')).not.toBeInTheDocument();
    expect(screen.queryByText('Failure Notifications')).not.toBeInTheDocument();
  });
});

const adminUser = {
  userId: 1,
  firstName: 'Superset',
  lastName: 'Admin',
  email: 'admin@example.com',
  username: 'admin',
  roles: { Admin: [] },
  permissions: {},
};

const gammaUser = { ...adminUser, roles: { Gamma: [] } };

test('Run As fields default to the current user for admins on new alerts', async () => {
  render(<AlertReportModal {...generateMockedProps(false)} alert={null} />, {
    useRedux: true,
    initialState: { user: adminUser },
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  const runAs = await screen.findByRole('combobox', { name: /^run as:/i });
  expect(runAs).toBeEnabled();
  expect(
    within(screen.getByTestId('run-as-field')).getByText('Superset Admin'),
  ).toBeInTheDocument();
  await userEvent.click(screen.getByTestId('alert-condition-panel'));
  expect(
    screen.getByRole('combobox', { name: /^Run alert query as type(: |$)/ }),
  ).toBeEnabled();
});

test('non-admins cannot search for users or choose executor rules', async () => {
  render(<AlertReportModal {...generateMockedProps(true)} alert={null} />, {
    useRedux: true,
    initialState: { user: gammaUser },
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  expect(
    await screen.findByText('Content and permissions'),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('combobox', { name: /^Run as type(: |$)/ }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole('combobox', { name: /^run as:/i }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole('combobox', { name: /^Run alert query as type(: |$)/ }),
  ).not.toBeInTheDocument();
});

test('editing a legacy schedule preserves the application default executor', async () => {
  // Edit mode: the mocked schedule payload has no run_as (legacy executor).
  render(<AlertReportModal {...generateMockedProps(false, true)} />, {
    useRedux: true,
    initialState: { user: adminUser },
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  expect(await screen.findByText('Application default')).toBeInTheDocument();
});

test('shows the operator Run as tooltip', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true)} />, {
    useRedux: true,
    initialState: {
      user: adminUser,
      common: {
        conf: {
          ALERT_REPORTS_RUN_AS_TOOLTIP:
            'Uses the internal System report account.',
        },
      },
    },
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await userEvent.hover(
    within(screen.getByTestId('run-as-field')).getByRole('button', {
      name: 'Show info tooltip',
    }),
  );
  expect(
    await screen.findByText(/Uses the internal System report account\./),
  ).toBeInTheDocument();
});

test('admins can return a specific user to the application default', async () => {
  render(<AlertReportModal {...generateMockedProps(false)} alert={null} />, {
    useRedux: true,
    initialState: { user: adminUser },
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  const typePicker = await screen.findByRole('combobox', {
    name: /^Run as type(: |$)/,
  });
  expect(
    within(screen.getByTestId('run-as-field')).getByText('Specific user'),
  ).toBeInTheDocument();
  await userEvent.click(typePicker);
  await userEvent.click(await screen.findByText('Application default'));

  expect(
    screen
      .getByTestId('run-as-field')
      .querySelector(selectedValueSelector('Application default')),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('combobox', { name: /^run as:/i }),
  ).not.toBeInTheDocument();
});

test('alerts toggle attachment controls and restore their selected format', async () => {
  render(<AlertReportModal {...generateMockedProps(false)} alert={null} />, {
    useRedux: true,
    initialState: { user: adminUser },
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  const toggle = screen.getByRole('switch', { name: 'Include attachment' });
  expect(toggle).toBeChecked();
  const format = screen.getByRole('combobox', { name: /select format/i });
  await userEvent.click(format);
  expect(screen.queryByText('No attachment')).not.toBeInTheDocument();
  await userEvent.click(await screen.findByText('Send as PDF'));
  await userEvent.click(toggle);
  expect(
    screen.queryByRole('combobox', { name: /^Select content type(: |$)/ }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole('combobox', { name: /select format/i }),
  ).not.toBeInTheDocument();
  await userEvent.click(toggle);
  expect(screen.getByText('Send as PDF')).toBeInTheDocument();
});

test('admins can choose only a specific user or application default', async () => {
  render(<AlertReportModal {...generateMockedProps(false)} alert={null} />, {
    useRedux: true,
    initialState: { user: adminUser },
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  const typePicker = await screen.findByRole('combobox', {
    name: /^Run as type(: |$)/,
  });
  await userEvent.click(typePicker);
  expect(await screen.findAllByText('Specific user')).not.toHaveLength(0);
  expect(await screen.findByText('Application default')).toBeInTheDocument();
  expect(
    screen.queryByText('Creator, if still an editor'),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole('combobox', { name: /^run as:/i }),
  ).toBeInTheDocument();
  await userEvent.click(screen.getByTestId('alert-condition-panel'));
  expect(screen.getByText('Same as "Run as"')).toBeInTheDocument();
});

test('non-admins are warned and can take over both alert executors', async () => {
  fetchMock.put(
    'glob:*/api/v1/report/1',
    { id: 1, result: {} },
    { name: 'take-over' },
  );
  render(<AlertReportModal {...generateMockedProps(false, true)} />, {
    useRedux: true,
    initialState: { user: gammaUser },
  });
  expect(
    screen.queryByText(
      /Changing the attachment content or recipients requires/,
    ),
  ).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId('contents-panel'));
  expect(
    await screen.findByText(
      /Changing the attachment content or recipients requires updating it to execute with your permissions/,
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      /Changing the alert condition requires its query to execute with your permissions/,
    ),
  ).toBeInTheDocument();
  await userEvent.click(
    screen.getByRole('button', { name: 'Execute using my permissions' }),
  );
  expect(
    screen.queryByText(
      /Changing the attachment content or recipients requires/,
    ),
  ).not.toBeInTheDocument();
  expect(
    screen.getByText(/Changes take effect when you save/),
  ).toBeInTheDocument();
  await waitFor(() =>
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled(),
  );
  await userEvent.click(screen.getByRole('button', { name: /save/i }));
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('take-over')).toHaveLength(1),
  );
  const [call] = fetchMock.callHistory.calls('take-over');
  expect(JSON.parse(call.options.body as string)).toMatchObject({
    run_as: gammaUser.userId,
    run_as_type: 'fixed_user',
    run_alert_query_as: gammaUser.userId,
    run_alert_query_as_type: 'fixed_user',
  });
});

test('an alert without an asset can save only while attachments are off', async () => {
  fetchMock.get('glob:*/api/v1/report/90', {
    result: {
      ...generateMockPayload(true),
      id: 90,
      dashboard: null,
      chart: null,
      report_format: 'NONE',
    },
  });
  fetchMock.put(
    'glob:*/api/v1/report/90',
    { id: 90, result: {} },
    { name: 'save-no-asset' },
  );
  render(
    <AlertReportModal
      {...generateMockedProps(false, true)}
      alert={{ ...validAlert, id: 90 }}
    />,
    {
      useRedux: true,
      initialState: { user: adminUser },
    },
  );
  await waitFor(() =>
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled(),
  );
  await userEvent.click(screen.getByTestId('contents-panel'));
  const toggle = screen.getByRole('switch', { name: 'Include attachment' });
  expect(toggle).not.toBeChecked();
  expect(
    screen.queryByRole('combobox', { name: /^Select content type(: |$)/ }),
  ).not.toBeInTheDocument();
  await userEvent.click(toggle);
  await waitFor(() =>
    expect(screen.getByRole('button', { name: /save/i })).toBeDisabled(),
  );
  await userEvent.click(toggle);
  await waitFor(() =>
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled(),
  );
  await userEvent.click(screen.getByRole('button', { name: /save/i }));
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('save-no-asset')).toHaveLength(1),
  );
  const [call] = fetchMock.callHistory.calls('save-no-asset');
  const payload = JSON.parse(call.options.body as string);
  expect(payload.report_format).toBe('NONE');
  expect(payload).not.toHaveProperty('dashboard');
  expect(payload).not.toHaveProperty('chart');
  expect(payload).not.toHaveProperty('extra');
});

test('an attachment-free alert cannot select a missing content executor', async () => {
  fetchMock.get('glob:*/api/v1/report/91', {
    result: {
      ...generateMockPayload(true),
      id: 91,
      chart: null,
      dashboard: null,
      report_format: 'NONE',
      run_as: null,
      run_as_type: null,
      run_alert_query_as: {
        id: adminUser.userId,
        first_name: adminUser.firstName,
        last_name: adminUser.lastName,
      },
      run_alert_query_as_type: 'fixed_user',
    },
  });
  render(
    <AlertReportModal
      {...generateMockedProps(false, true)}
      alert={{ ...validAlert, id: 91 }}
    />,
    { useRedux: true, initialState: { user: adminUser } },
  );

  await userEvent.click(screen.getByTestId('contents-panel'));
  const typePicker = await screen.findByRole('combobox', {
    name: /^Run as type(: |$)/,
  });
  await userEvent.click(typePicker);
  await userEvent.click(await screen.findByText('Specific user'));

  await waitFor(() =>
    expect(screen.getByRole('button', { name: /save/i })).toBeDisabled(),
  );
});

test('reports always show content controls without an attachment toggle', async () => {
  render(<AlertReportModal {...generateMockedProps(true)} alert={null} />, {
    useRedux: true,
    initialState: { user: adminUser },
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  expect(
    screen.queryByRole('switch', { name: 'Include attachment' }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole('combobox', { name: /^Select content type(: |$)/ }),
  ).toBeInTheDocument();
});

test('global attachment policy hides both the alert toggle and attachment controls', async () => {
  fetchMock.removeRoute(configurationEndpoint);
  fetchMock.get(
    configurationEndpoint,
    {
      result: { ...mockReportConfiguration, alerts_attach_reports: false },
    },
    { name: configurationEndpoint },
  );
  try {
    render(<AlertReportModal {...generateMockedProps(false)} alert={null} />, {
      useRedux: true,
      initialState: { user: adminUser },
    });
    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(
      'No attachment will be generated. Saved attachment settings are retained.',
    );
    expect(
      screen.queryByRole('switch', { name: 'Include attachment' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('combobox', { name: /^Select content type(: |$)/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('checkbox', {
        name: /include a link back to superset/i,
      }),
    ).toBeInTheDocument();
  } finally {
    fetchMock.removeRoute(configurationEndpoint);
    fetchMock.get(
      configurationEndpoint,
      { result: mockReportConfiguration },
      { name: configurationEndpoint },
    );
  }
});

test('Changing the first Teams method preserves the following destination', async () => {
  mockNotificationMethods = ['Email', 'Teams'];
  fetchMock.get('glob:*/api/v1/report/92', {
    result: {
      ...generateMockPayload(true),
      id: 92,
      report_format: 'NONE',
      recipients: [
        { id: 1, type: 'Teams', recipient_config_json: '{"target":"ops"}' },
        { id: 2, type: 'Teams', recipient_config_json: '{"target":"finance"}' },
      ],
    },
  });
  fetchMock.get(
    'glob:*/api/v1/report/teams_destinations/',
    {
      result: [
        { key: 'ops', label: 'Operations', available: true },
        { key: 'finance', label: 'Finance', available: false },
      ],
    },
    { name: 'teams-destinations' },
  );
  fetchMock.put(
    'glob:*/api/v1/report/92',
    { id: 92, result: {} },
    { name: 'save-teams' },
  );
  try {
    render(
      <AlertReportModal
        {...generateMockedProps(false, true)}
        alert={{ ...validAlert, id: 92 }}
      />,
      {
        useRedux: true,
        initialState: { user: adminUser },
      },
    );
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /save/i })).toBeEnabled(),
    );
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    expect(
      await screen.findByText('Finance (Bot installation required)'),
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole('combobox', { name: /^Teams destination(: |$)/ }),
    ).toHaveLength(2);
    expect(
      screen.getByText(/Add another notification method/i),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('contents-panel'));
    const attachmentToggle = screen.getByRole('switch', {
      name: 'Include attachment',
    });
    await userEvent.click(attachmentToggle);
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /save/i })).toBeDisabled(),
    );
    await userEvent.click(attachmentToggle);
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /save/i })).toBeEnabled(),
    );
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    expect(
      screen.getByText('Finance (Bot installation required)'),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getAllByRole('combobox', { name: /^Delivery method/ })[0],
    );
    await userEvent.click(await screen.findByText('Email'));
    await addAsyncSelectValue(
      /email recipients/i,
      'owner@example.com',
      reportUsersEndpoint,
    );
    await userEvent.click(screen.getByRole('button', { name: /save/i }));
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('save-teams')).toHaveLength(1),
    );
    const [call] = fetchMock.callHistory.calls('save-teams');
    expect(JSON.parse(call.options.body as string)).toMatchObject({
      report_format: 'NONE',
      recipients: [
        {
          type: 'Email',
          recipient_config_json: {
            target: 'owner@example.com',
            ccTarget: '',
            bccTarget: '',
          },
        },
        { type: 'Teams', recipient_config_json: { target: 'finance' } },
      ],
    });
    expect(JSON.parse(call.options.body as string).recipients).toEqual([
      {
        type: 'Email',
        recipient_config_json: {
          target: 'owner@example.com',
          ccTarget: '',
          bccTarget: '',
        },
      },
      { type: 'Teams', recipient_config_json: { target: 'finance' } },
    ]);
  } finally {
    fetchMock.removeRoute('teams-destinations');
    fetchMock.removeRoute('save-teams');
  }
});

test.each([
  ['an active alert', true, false],
  ['an inactive alert', false, false],
  ['pausing an alert', true, true],
])('Teams unavailable integration allows %s', async (_, active, pause) => {
  const id = pause ? 193 : active ? 194 : 195;
  mockNotificationMethods = ['Email', 'Slack'];
  fetchMock.get(`glob:*/api/v1/report/${id}`, {
    result: {
      ...generateMockPayload(true),
      id,
      active,
      report_format: 'NONE',
      recipients: [
        {
          id: 1,
          type: 'Teams',
          recipient_config_json: '{"target":"removed-key"}',
        },
        { id: 2, type: 'Slack', recipient_config_json: { target: 'C123' } },
      ],
    },
  });
  fetchMock.get(
    'glob:*/api/v1/report/teams_destinations/',
    { result: [] },
    { name: 'teams-unavailable' },
  );
  fetchMock.put(
    `glob:*/api/v1/report/${id}`,
    { id, result: {} },
    {
      name: 'teams-unavailable-save',
    },
  );
  try {
    render(
      <AlertReportModal
        {...generateMockedProps(false, true)}
        alert={{ ...validAlert, id }}
      />,
      { useRedux: true, initialState: { user: adminUser } },
    );
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    expect(
      await screen.findByText('removed-key (Unavailable)'),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(/Teams delivery is unavailable/),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('general-information-panel'));
    const description = screen.getByPlaceholderText(
      /include description to be sent with alert/i,
    );
    await userEvent.clear(description);
    await userEvent.type(description, 'Updated description');
    if (pause) await userEvent.click(screen.getByRole('switch'));
    const save = screen.getByRole('button', { name: /save/i });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    const slackTarget = screen.getByTestId('recipients');
    fireEvent.change(slackTarget, { target: { value: 'C456' } });
    await waitFor(() => expect(save).toBeDisabled());
    fireEvent.change(slackTarget, { target: { value: 'C123' } });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls('teams-unavailable-save'),
      ).toHaveLength(1),
    );
    const [call] = fetchMock.callHistory.calls('teams-unavailable-save');
    expect(JSON.parse(call.options.body as string)).toMatchObject({
      active: pause ? false : active,
      description: 'Updated description',
      report_format: 'NONE',
      recipients: [
        { type: 'Teams', recipient_config_json: { target: 'removed-key' } },
        {
          type: 'Slack',
          recipient_config_json: {
            target: 'C123',
            ccTarget: '',
            bccTarget: '',
          },
        },
      ],
    });
  } finally {
    fetchMock.removeRoute(`glob:*/api/v1/report/${id}`);
    fetchMock.removeRoute('teams-unavailable');
    fetchMock.removeRoute('teams-unavailable-save');
  }
});

test('Teams unavailable saved keys can be replaced without losing inactive state', async () => {
  mockNotificationMethods = ['Email', 'Teams'];
  fetchMock.get('glob:*/api/v1/report/94', {
    result: {
      ...generateMockPayload(true),
      id: 94,
      active: false,
      report_format: 'NONE',
      recipients: [
        {
          id: 1,
          type: 'Teams',
          recipient_config_json: { target: 'removed-key' },
        },
      ],
    },
  });
  fetchMock.get(
    'glob:*/api/v1/report/teams_destinations/',
    {
      result: [{ key: 'ops', label: 'Operations', available: false }],
    },
    { name: 'teams-replacement' },
  );
  fetchMock.put(
    'glob:*/api/v1/report/94',
    { id: 94, result: {} },
    { name: 'teams-replacement-save' },
  );
  try {
    render(
      <AlertReportModal
        {...generateMockedProps(false, true)}
        alert={{ ...validAlert, id: 94 }}
      />,
      {
        useRedux: true,
        initialState: { user: adminUser },
      },
    );
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    expect(
      await screen.findByText('removed-key (Unavailable)'),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole('combobox', { name: /^Teams destination(: |$)/ }),
    );
    await userEvent.click(
      await screen.findByText('Operations (Bot installation required)'),
    );
    expect(
      screen.queryByText(/This saved Teams destination is unavailable/),
    ).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /save/i }));
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls('teams-replacement-save'),
      ).toHaveLength(1),
    );
    const [call] = fetchMock.callHistory.calls('teams-replacement-save');
    const payload = JSON.parse(call.options.body as string);
    expect(payload.active).toBe(false);
    expect(payload.report_format).toBe('NONE');
    expect(payload.recipients).toEqual([
      { type: 'Teams', recipient_config_json: { target: 'ops' } },
    ]);
  } finally {
    fetchMock.removeRoute('teams-replacement');
    fetchMock.removeRoute('teams-replacement-save');
  }
});

test('Teams saved recipients stay visible and replaceable when the optional SDK is unavailable', async () => {
  mockNotificationMethods = ['Email'];
  fetchMock.get('glob:*/api/v1/report/95', {
    result: {
      ...generateMockPayload(true),
      id: 95,
      report_format: 'NONE',
      recipients: [
        { id: 1, type: 'Teams', recipient_config_json: '{"target":"ops"}' },
      ],
    },
  });
  fetchMock.get(
    'glob:*/api/v1/report/teams_destinations/',
    { result: [] },
    { name: 'teams-sdk-missing' },
  );
  try {
    render(
      <AlertReportModal
        {...generateMockedProps(false, true)}
        alert={{ ...validAlert, id: 95 }}
      />,
      {
        useRedux: true,
        initialState: { user: adminUser },
      },
    );
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    expect(await screen.findByText('ops (Unavailable)')).toBeInTheDocument();
    expect(
      screen.getByText(
        /Teams delivery is unavailable.*optional Teams dependency/,
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('combobox', { name: /^Teams destination(: |$)/ }),
    ).toBeDisabled();
    const save = screen.getByRole('button', { name: /save/i });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(screen.getByTestId('general-information-panel'));
    await userEvent.click(screen.getByRole('switch'));
    await waitFor(() => expect(save).toBeDisabled());
    await userEvent.click(screen.getByRole('switch'));
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    await userEvent.click(
      screen.getByRole('combobox', { name: /^Delivery method/ }),
    );
    await userEvent.click(await screen.findByText('Email'));
    expect(
      screen.queryByRole('combobox', { name: /^Teams destination(: |$)/ }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('ops (Unavailable)')).not.toBeInTheDocument();
  } finally {
    fetchMock.removeRoute('teams-sdk-missing');
  }
});

test.each(['PNG', 'CSV'])(
  'Teams edits normalize saved %s format when attachments are globally disabled',
  async reportFormat => {
    mockNotificationMethods = ['Email', 'Teams'];
    fetchMock.removeRoute(configurationEndpoint);
    fetchMock.get(
      configurationEndpoint,
      {
        result: { ...mockReportConfiguration, alerts_attach_reports: false },
      },
      { name: configurationEndpoint },
    );
    fetchMock.get(
      'glob:*/api/v1/report/96',
      {
        result: {
          ...generateMockPayload(true),
          id: 96,
          report_format: reportFormat,
          recipients: [
            {
              id: 1,
              type: 'Email',
              recipient_config_json: { target: 'test@example.com' },
            },
          ],
        },
      },
      { name: 'teams-saved-format' },
    );
    fetchMock.get(
      'glob:*/api/v1/report/teams_destinations/',
      {
        result: [{ key: 'ops', label: 'Operations', available: true }],
      },
      { name: 'teams-hidden-attachments' },
    );
    fetchMock.put(
      'glob:*/api/v1/report/96',
      { id: 96, result: {} },
      { name: 'save-teams-hidden' },
    );
    try {
      render(
        <AlertReportModal
          {...generateMockedProps(false, true)}
          alert={{ ...validAlert, id: 96 }}
        />,
        {
          useRedux: true,
          initialState: { user: adminUser },
        },
      );
      await userEvent.click(screen.getByTestId('notification-method-panel'));
      await userEvent.click(
        screen.getByRole('combobox', { name: /^Delivery method/ }),
      );
      await userEvent.click(await screen.findByText('Teams'));
      await userEvent.click(
        screen.getByRole('combobox', { name: /^Teams destination(: |$)/ }),
      );
      await userEvent.click(await screen.findByText('Operations'));
      await waitFor(() =>
        expect(screen.getByRole('button', { name: /save/i })).toBeEnabled(),
      );
      await userEvent.click(screen.getByRole('button', { name: /save/i }));
      await waitFor(() =>
        expect(fetchMock.callHistory.calls('save-teams-hidden')).toHaveLength(
          1,
        ),
      );
      const [call] = fetchMock.callHistory.calls('save-teams-hidden');
      expect(JSON.parse(call.options.body as string)).toMatchObject({
        report_format: 'NONE',
        recipients: [
          { type: 'Teams', recipient_config_json: { target: 'ops' } },
        ],
      });
    } finally {
      fetchMock.removeRoute('teams-saved-format');
      fetchMock.removeRoute('teams-hidden-attachments');
      fetchMock.removeRoute('save-teams-hidden');
      fetchMock.removeRoute(configurationEndpoint);
      fetchMock.get(
        configurationEndpoint,
        { result: mockReportConfiguration },
        { name: configurationEndpoint },
      );
    }
  },
);

test('A blank Teams destination blocks saving alongside a valid Email recipient', async () => {
  mockNotificationMethods = ['Email', 'Teams'];
  fetchMock.get(
    'glob:*/api/v1/report/97',
    {
      result: { ...generateMockPayload(true), id: 97, report_format: 'NONE' },
    },
    { name: 'teams-blank-report' },
  );
  fetchMock.get(
    'glob:*/api/v1/report/teams_destinations/',
    {
      result: [{ key: 'ops', label: 'Operations', available: true }],
    },
    { name: 'teams-blank-destinations' },
  );
  try {
    render(
      <AlertReportModal
        {...generateMockedProps(false, true)}
        alert={{ ...validAlert, id: 97 }}
      />,
      { useRedux: true, initialState: { user: adminUser } },
    );
    const save = screen.getByRole('button', { name: /save/i });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    await userEvent.click(screen.getByText(/Add another notification method/i));
    await userEvent.click(
      screen.getAllByRole('combobox', { name: /^Delivery method/ })[1],
    );
    await userEvent.click(
      await screen.findByText('Teams', {
        selector: '.ant-select-item-option-content',
      }),
    );
    const destination = await screen.findByRole('combobox', {
      name: /^Teams destination(: |$)/,
    });
    await waitFor(() => expect(save).toBeDisabled());
    await userEvent.click(destination);
    await userEvent.click(await screen.findByText('Operations'));
    await waitFor(() => expect(save).toBeEnabled());
  } finally {
    fetchMock.removeRoute('teams-blank-report');
    fetchMock.removeRoute('teams-blank-destinations');
  }
});

const sftpReport = (id: number, overrides = {}) => ({
  result: {
    ...generateMockPayload(false),
    id,
    type: 'Report',
    active: true,
    report_format: 'CSV',
    recipients: [
      {
        id: 1,
        type: 'SFTP',
        recipient_config_json: '{"target":"finance","path":"daily"}',
      },
    ],
    ...overrides,
  },
});

const mockSftp = (id: number, report: object, servers: object[]) => {
  fetchMock.get(`glob:*/api/v1/report/${id}`, report, { name: 'sftp-report' });
  fetchMock.put(
    `glob:*/api/v1/report/${id}`,
    { id, result: {} },
    { name: 'sftp-save' },
  );
  fetchMock.get(
    'glob:*/api/v1/report/sftp_servers/',
    { result: servers },
    { name: 'sftp-servers' },
  );
  render(
    <AlertReportModal
      {...generateMockedProps(true, true, false)}
      alert={{ ...validAlert, id }}
    />,
    { useRedux: true, initialState: { user: adminUser } },
  );
};

const removeSftpMocks = () =>
  ['sftp-report', 'sftp-save', 'sftp-servers'].forEach(name =>
    fetchMock.removeRoute(name),
  );

test('a report can be sent to an SFTP server and folder', async () => {
  mockNotificationMethods = ['Email', 'SFTP'];
  mockSftp(
    111,
    sftpReport(111, { recipients: generateMockPayload().recipients }),
    [{ key: 'finance', label: 'Finance drop' }],
  );
  try {
    const save = screen.getByRole('button', { name: /save/i });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    await userEvent.click(
      screen.getByRole('combobox', { name: /^Delivery method/ }),
    );
    await userEvent.click(
      await screen.findByText('SFTP', {
        selector: '.ant-select-item-option-content',
      }),
    );
    const server = await screen.findByRole('combobox', { name: /SFTP server/ });
    await waitFor(() => expect(save).toBeDisabled());
    await userEvent.click(server);
    await userEvent.click(await screen.findByText('Finance drop'));
    await userEvent.type(
      screen.getByRole('textbox', { name: 'Folder' }),
      'daily',
    );
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('sftp-save')).toHaveLength(1),
    );
    const [call] = fetchMock.callHistory.calls('sftp-save');
    expect(JSON.parse(call.options.body as string)).toMatchObject({
      report_format: 'CSV',
      recipients: [
        {
          type: 'SFTP',
          recipient_config_json: { target: 'finance', path: 'daily' },
        },
      ],
    });
  } finally {
    removeSftpMocks();
  }
});

test('an SFTP report without a folder stores only the server', async () => {
  mockNotificationMethods = ['Email', 'SFTP'];
  mockSftp(112, sftpReport(112), [{ key: 'finance', label: 'Finance drop' }]);
  try {
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    const folder = await screen.findByRole('textbox', { name: 'Folder' });
    expect(folder).toHaveValue('daily');
    await userEvent.clear(folder);
    const save = screen.getByRole('button', { name: /save/i });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('sftp-save')).toHaveLength(1),
    );
    const [call] = fetchMock.callHistory.calls('sftp-save');
    expect(JSON.parse(call.options.body as string).recipients).toEqual([
      { type: 'SFTP', recipient_config_json: { target: 'finance' } },
    ]);
  } finally {
    removeSftpMocks();
  }
});

test('an SFTP report cannot switch to the text format', async () => {
  mockNotificationMethods = ['Email', 'SFTP'];
  mockSftp(113, sftpReport(113), [{ key: 'finance', label: 'Finance drop' }]);
  try {
    const save = screen.getByRole('button', { name: /save/i });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(screen.getByTestId('contents-panel'));
    await userEvent.click(
      screen.getByRole('combobox', { name: /Select format/ }),
    );
    await userEvent.click(await screen.findByText('Send as text'));
    await waitFor(() => expect(save).toBeDisabled());
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    expect(
      await screen.findByText(/SFTP delivery requires a report in PNG/),
    ).toBeInTheDocument();
  } finally {
    removeSftpMocks();
  }
});

test('a removed SFTP server only blocks delivery changes', async () => {
  mockNotificationMethods = ['Email'];
  mockSftp(114, sftpReport(114), []);
  try {
    const save = screen.getByRole('button', { name: /save/i });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(screen.getByTestId('notification-method-panel'));
    expect(
      await screen.findByText(/SFTP delivery is not configured/),
    ).toBeInTheDocument();
    await userEvent.type(
      screen.getByRole('textbox', { name: 'Folder' }),
      '/new',
    );
    await waitFor(() => expect(save).toBeDisabled());
  } finally {
    removeSftpMocks();
  }
});

test('save validation errors remain readable in the form', async () => {
  fetchMock.get(
    'glob:*/api/v1/report/101',
    { result: { ...generateMockPayload(), id: 101 } },
    { name: 'draft-save-record' },
  );
  fetchMock.put(
    'glob:*/api/v1/report/101',
    {
      status: 422,
      body: {
        message: {
          dashboard: [
            'Publish the dashboard or add the execution account as an editor.',
          ],
        },
      },
    },
    { name: 'draft-save-error' },
  );
  render(
    <AlertReportModal
      {...generateMockedProps(true, true)}
      alert={{ ...validAlert, id: 101 }}
    />,
    {
      useRedux: true,
      initialState: { user: adminUser },
    },
  );
  await waitFor(() =>
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled(),
  );
  await userEvent.click(screen.getByRole('button', { name: /save/i }));
  expect(await screen.findByText('Could not save this schedule')).toBeVisible();
  expect(
    screen.getByText(
      'Publish the dashboard or add the execution account as an editor.',
    ),
  ).toBeVisible();
  fetchMock.removeRoute('draft-save-error');
  fetchMock.removeRoute('draft-save-record');
});

test('dashboard picker marks drafts without marking published dashboards', async () => {
  fetchMock.removeRoute(reportDashboardEndpoint);
  fetchMock.get(
    reportDashboardEndpoint,
    {
      count: 2,
      result: [
        { value: 21, text: 'Unpublished example', extra: { published: false } },
        { value: 22, text: 'Published example', extra: { published: true } },
      ],
    },
    { name: reportDashboardEndpoint },
  );
  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
    initialState: { user: adminUser },
  });
  await userEvent.click(screen.getByTestId('contents-panel'));
  await userEvent.click(
    await screen.findByRole('combobox', { name: /^dashboard(: |$)/i }),
  );
  await waitFor(() =>
    expect(screen.getByText('Unpublished example (Draft)')).toBeVisible(),
  );
  expect(screen.getByText('Published example')).toBeVisible();
  expect(
    screen.queryByText('Published example (Draft)'),
  ).not.toBeInTheDocument();
});

const TWO_YEARS = '2024-11-23T00:00:00 : 2026-11-23T00:00:00';
const LIMIT_ERROR_ID = 'NATIVE_FILTER-time-limit-error';
const RESOLVED_RANGES: Record<string, { since: string; until: string }> = {
  [TWO_YEARS]: { since: '2024-11-23T00:00:00', until: '2026-11-23T00:00:00' },
  'Last month': { since: '2026-10-23T00:00:00', until: '2026-11-23T00:00:00' },
};
const YEAR_SPAN = checkLimit('global', 365, 'P1D', '365 days');
const THIRTY_DAYS = checkLimit('dataset', 30, 'P1D', '30 days');
const SEVEN_DAYS = checkLimit('dataset', 7, 'P1D', '7 days');
// The server's answers at 2026-11-23 12:00 UTC, per policy. Checks sent
// without `on_dashboard` get the other limit line.
const LIMITED_CHECK_ANSWERS: {
  levels: Level[];
  dashboardLine: string;
  line: string;
  answer: CheckAnswer;
}[] = [
  {
    levels: [
      { source: 'global', policy: span(365) },
      { source: 'dashboard', policy: span(null) },
    ],
    dashboardLine: 'Limit on this dashboard: up to 365 days',
    line: 'Admin limit: up to 365 days.',
    answer: {
      limits: {
        ...spanLimits(YEAR_SPAN),
        line_parts: 'up to 365 days',
      },
      ranges: {
        [TWO_YEARS]: checkedRange('2024-11-23', '2026-11-23', [
          spanFailure(YEAR_SPAN, '730 days', '2025-11-23'),
        ]),
        'Current day': checkedRange('2026-11-23', '2026-11-24'),
        'Current month': checkedRange('2026-11-01', '2026-12-01'),
        'Current quarter': checkedRange('2026-10-01', '2027-01-01'),
        'Current week': checkedRange('2026-11-23', '2026-11-30'),
        'Current year': checkedRange('2026-01-01', '2027-01-01'),
        'Last day': checkedRange('2026-11-22', '2026-11-23'),
        'Last month': checkedRange('2026-10-23', '2026-11-23'),
        'Last quarter': checkedRange('2026-08-23', '2026-11-23'),
        'Last week': checkedRange('2026-11-16', '2026-11-23'),
        'Last year': checkedRange('2025-11-23', '2026-11-23'),
        'No filter': checkedRange(null, null, [
          unboundedFailure(
            'Choose a start and an end date. Time range limits are on.',
          ),
        ]),
        'month to date': checkedRange('2026-11-01', '2026-11-24'),
        'previous calendar month': checkedRange('2026-10-01', '2026-11-01'),
        'previous calendar quarter': checkedRange('2026-07-01', '2026-10-01'),
        'previous calendar week': checkedRange('2026-11-16', '2026-11-23'),
        'previous calendar year': checkedRange('2025-01-01', '2026-01-01'),
        'quarter to date': checkedRange('2026-10-01', '2026-11-24'),
        'week to date': checkedRange('2026-11-23', '2026-11-24'),
        'year to date': checkedRange('2026-01-01', '2026-11-24'),
      },
    },
  },
  {
    levels: [
      { source: 'global', policy: span(365) },
      { source: 'dataset', policy: span(30) },
      { source: 'dashboard', policy: span(null) },
    ],
    dashboardLine: 'Limit on this dashboard: up to 30 days',
    line: 'Limit on this dataset: up to 30 days.',
    answer: {
      limits: {
        ...spanLimits(THIRTY_DAYS),
        line_parts: 'up to 30 days',
      },
      ranges: {
        'Last month': checkedRange('2026-10-23', '2026-11-23', [
          spanFailure(THIRTY_DAYS, '31 days', '2026-10-24'),
        ]),
      },
    },
  },
  {
    levels: [
      { source: 'global', policy: span(365) },
      { source: 'dataset', policy: span(7) },
      { source: 'dashboard', policy: span(null) },
    ],
    dashboardLine: 'Limit on this dashboard: up to 7 days',
    line: 'Limit on this dataset: up to 7 days.',
    answer: {
      limits: {
        ...spanLimits(SEVEN_DAYS),
        line_parts: 'up to 7 days',
      },
      ranges: {
        'Last month': checkedRange('2026-10-23', '2026-11-23', [
          spanFailure(SEVEN_DAYS, '31 days', '2026-11-16'),
        ]),
      },
    },
  },
];
const limitedCheckAnswer = (request: CheckRequest): CheckAnswer => {
  const known = LIMITED_CHECK_ANSWERS.find(entry =>
    isEqual(entry.levels, request.levels),
  );
  return known
    ? {
        ...known.answer,
        limits: {
          ...known.answer.limits,
          line: request.on_dashboard ? known.dashboardLine : known.line,
        },
      }
    : { ranges: {} };
};
const limitedTimeFilter = {
  ...tabsWithFilters.result.native_filters.all[0],
  id: 'NATIVE_FILTER-time',
  name: 'Time range',
  filterType: 'filter_time',
  chartsInScope: [11],
};

type LimitedChart = { id: number; form_data: { datasource?: string } };
type RenderedChartsAnswer = {
  rendered: number[];
  hidden: number[];
  unplaced_rendered: boolean;
};
const RENDERED_CHARTS_ENDPOINT = 'glob:*/api/v1/report/rendered_charts/*';
// What the server answers for a layout without tabs: every chart renders.
const everyChartRendered: RenderedChartsAnswer = {
  rendered: [],
  hidden: [],
  unplaced_rendered: true,
};
const renderedChartsQuery = (url: string) =>
  rison.decode(
    decodeURIComponent(new URL(url).searchParams.get('q') ?? ''),
  ) as { dashboard_id: number; dashboard_state: Record<string, unknown> };

async function renderLimitedTimeFilterReport({
  stored,
  filters = [limitedTimeFilter],
  limits = dashboardLimits(),
  charts = [],
  anchor,
  rendered = everyChartRendered,
  isReport = true,
}: {
  stored: string | string[];
  filters?: (typeof limitedTimeFilter)[];
  limits?: ReturnType<typeof dashboardLimits> | { status: number };
  charts?: LimitedChart[] | { status: number } | object;
  anchor?: string;
  rendered?:
    | RenderedChartsAnswer
    | ((anchor: unknown) => RenderedChartsAnswer)
    | { status: number }
    | object;
  isReport?: boolean;
}) {
  const values = Array.isArray(stored) ? stored : [stored];
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    {
      result: {
        ...tabsWithFilters.result,
        native_filters: { all: filters, TAB_1: filters },
      },
    },
    { name: tabsEndpoint },
  );
  fetchMock.get(
    'glob:*/api/v1/report/97',
    {
      result: {
        ...generateMockPayload(true),
        id: 97,
        type: isReport ? 'Report' : 'Alert',
        extra: {
          dashboard: {
            ...(anchor && { anchor }),
            nativeFilters: filters.map((filter, index) => ({
              nativeFilterId: filter.id,
              filterType: 'filter_time',
              filterName: filter.name,
              columnName: filter.name,
              filterValues: [values[index]],
            })),
          },
        },
      },
    },
    { name: 'get-limited-report' },
  );
  fetchMock.get('glob:*/api/v1/dashboard/1/time_range_limits/', limits, {
    name: 'dashboard-limits',
  });
  fetchMock.get(
    'glob:*/api/v1/dashboard/1/charts',
    Array.isArray(charts) ? { result: charts } : charts,
    { name: 'dashboard-charts' },
  );
  fetchMock.get(
    RENDERED_CHARTS_ENDPOINT,
    ({ url }: { url: string }) => {
      if (typeof rendered !== 'function') {
        return 'status' in rendered || !('rendered' in rendered)
          ? rendered
          : { result: rendered };
      }
      return {
        result: rendered(renderedChartsQuery(url).dashboard_state.anchor),
      };
    },
    { name: 'rendered-charts' },
  );
  fetchMock.get(
    'glob:*/api/v1/time_range/*',
    ({ url }: { url: string }) => {
      const query = rison.decode(
        decodeURIComponent(new URL(url).searchParams.get('q') ?? ''),
      ) as string | { timeRange: string }[];
      const ranges = Array.isArray(query)
        ? query
        : [{ timeRange: String(query) }];
      return {
        result: ranges.map(
          ({ timeRange }) =>
            RESOLVED_RANGES[timeRange] ?? { since: '', until: '' },
        ),
      };
    },
    { name: 'limited-time-range' },
  );
  fetchMock.post(
    CHECK_ROUTE,
    ({ options }: { options: { body?: unknown } }) => {
      const request = checkRequestOf(options);
      return checkResult(request, limitedCheckAnswer(request));
    },
    { name: 'limited-time-range-check' },
  );
  render(
    <AlertReportModal
      {...generateMockedProps(isReport, true)}
      alert={{ ...validAlert, id: 97 }}
    />,
    { useRedux: true, initialState: { user: adminUser } },
  );
  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
}

const removeLimitedRoutes = () => {
  for (const name of [
    'get-limited-report',
    'dashboard-limits',
    'dashboard-charts',
    'rendered-charts',
    'limited-time-range',
    'limited-time-range-check',
    'put-limited-report',
  ]) {
    try {
      fetchMock.removeRoute(name);
    } catch {
      // route may not exist when the test failed before adding it
    }
  }
  fetchMock.removeRoute(dashboardOneEndpoint);
  fetchMock.get(
    dashboardOneEndpoint,
    { result: { published: false } },
    { name: dashboardOneEndpoint },
  );
  mockedIsFeatureEnabled.mockImplementation(() => true);
};

test('with limits on, a stored report time range over the limit is flagged under the picker', async () => {
  try {
    await renderLimitedTimeFilterReport({ stored: TWO_YEARS });

    const message = await screen.findByText('Longer than 365 days');
    expect(message).toHaveAttribute('role', 'alert');
    expect(message).toHaveAttribute('id', LIMIT_ERROR_ID);
    expect(
      within(screen.getByTestId('time-range-trigger')).getByRole('button'),
    ).toHaveAttribute(
      'aria-describedby',
      expect.stringContaining(LIMIT_ERROR_ID),
    );
  } finally {
    removeLimitedRoutes();
  }
});

test('with limits on, the report time range picker hides No filter and shows the dashboard limit line', async () => {
  try {
    await renderLimitedTimeFilterReport({ stored: 'Last month' });
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls('dashboard-limits').length,
      ).toBeGreaterThan(0),
    );

    await userEvent.click(await screen.findByTestId('time-range-trigger'));

    expect(
      await screen.findByText(
        "No filter isn't offered while time range limits are on.",
      ),
    ).toBeInTheDocument();
    expect(
      await screen.findByText('Limit on this dashboard: up to 365 days'),
    ).toBeInTheDocument();
    fireEvent.mouseDown(
      screen.getByRole('combobox', { name: /^Range type(: |$)/ }),
    );
    expect(
      screen.queryByRole('option', { name: 'No filter' }),
    ).not.toBeInTheDocument();
    expect(document.getElementById(LIMIT_ERROR_ID)).toBeNull();
  } finally {
    removeLimitedRoutes();
  }
});

test('with limits on, a stored No filter is flagged under the picker', async () => {
  try {
    await renderLimitedTimeFilterReport({ stored: 'No filter' });

    expect(
      await screen.findByText(
        'Choose a start and an end date. Time range limits are on.',
      ),
    ).toHaveAttribute('id', LIMIT_ERROR_ID);
  } finally {
    removeLimitedRoutes();
  }
});

test('the report time range picker takes only the limits of datasets in the filter scope', async () => {
  try {
    await renderLimitedTimeFilterReport({
      stored: 'Last month',
      limits: dashboardLimits([
        { id: 5, days: 30 },
        { id: 6, days: 7 },
      ]),
      charts: [
        { id: 11, form_data: { datasource: '5__table' } },
        { id: 12, form_data: { datasource: '6__table' } },
      ],
    });

    expect(await screen.findByText('Longer than 30 days')).toHaveAttribute(
      'id',
      LIMIT_ERROR_ID,
    );
  } finally {
    removeLimitedRoutes();
  }
});

test.each(['off', 'on without a rule'])(
  'with time range limits %s, the report time range picker keeps No filter and flags nothing',
  async mode => {
    if (mode === 'off') {
      mockedIsFeatureEnabled.mockImplementation(
        flag => flag !== FeatureFlag.TimeRangeLimits,
      );
    }
    try {
      await renderLimitedTimeFilterReport({
        stored: TWO_YEARS,
        limits: dashboardLimits([], mode === 'off' ? 365 : null),
      });

      await userEvent.click(await screen.findByTestId('time-range-trigger'));
      fireEvent.mouseDown(
        await screen.findByRole('combobox', { name: /^Range type(: |$)/ }),
      );
      expect(
        await screen.findByRole('option', { name: 'No filter' }),
      ).toBeInTheDocument();
      expect(
        screen.queryByText(
          "No filter isn't offered while time range limits are on.",
        ),
      ).not.toBeInTheDocument();
      expect(document.getElementById(LIMIT_ERROR_ID)).toBeNull();
      expect(fetchMock.callHistory.calls('dashboard-limits')).toHaveLength(
        mode === 'off' ? 0 : 1,
      );
    } finally {
      removeLimitedRoutes();
    }
  },
);

// The server's answer for a grid holding one tab group, chart 11 on TAB_1
// and chart 12 on TAB_2: the anchored tab, else the first one, renders.
const twoTabRendered = (anchor: unknown): RenderedChartsAnswer =>
  anchor === 'TAB_2'
    ? { rendered: [12], hidden: [11], unplaced_rendered: true }
    : { rendered: [11], hidden: [12], unplaced_rendered: true };
const twoTabCharts = [
  { id: 11, form_data: { datasource: '5__table' } },
  { id: 12, form_data: { datasource: '6__table' } },
];
const bothTabsFilter = { ...limitedTimeFilter, chartsInScope: [11, 12] };

test.each([
  [undefined, 'Longer than 30 days'],
  ['TAB_1', 'Longer than 30 days'],
  ['TAB_2', 'Longer than 7 days'],
])(
  'with the report on tab %s, only the charts it renders set the time range limit',
  async (anchor, expected) => {
    try {
      await renderLimitedTimeFilterReport({
        stored: 'Last month',
        filters: [bothTabsFilter],
        anchor,
        rendered: twoTabRendered,
        limits: dashboardLimits([
          { id: 5, days: 30 },
          { id: 6, days: 7 },
        ]),
        charts: twoTabCharts,
      });

      expect(await screen.findByText(expected)).toHaveAttribute(
        'id',
        LIMIT_ERROR_ID,
      );
      const [call] = fetchMock.callHistory.calls('rendered-charts');
      expect(renderedChartsQuery(call.url)).toEqual({
        dashboard_id: 1,
        dashboard_state: anchor ? { anchor } : {},
      });
    } finally {
      removeLimitedRoutes();
    }
  },
);

test('time range limits that fail to load show the unavailable alert, and Retry loads them', async () => {
  try {
    await renderLimitedTimeFilterReport({
      stored: 'Last month',
      limits: { status: 500 },
    });

    expect(
      await screen.findByText(
        'Time range limits could not be loaded. Queries are paused to protect the database.',
      ),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('time-range-trigger')).not.toBeInTheDocument();

    fetchMock.removeRoute('dashboard-limits');
    fetchMock.get(
      'glob:*/api/v1/dashboard/1/time_range_limits/',
      dashboardLimits(),
      { name: 'dashboard-limits' },
    );
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));

    await userEvent.click(await screen.findByTestId('time-range-trigger'));
    expect(
      await screen.findByText('Limit on this dashboard: up to 365 days'),
    ).toBeInTheDocument();
  } finally {
    removeLimitedRoutes();
  }
});

const gridRendered: RenderedChartsAnswer = {
  rendered: [11, 12],
  hidden: [],
  unplaced_rendered: true,
};

test.each([
  ['the charts request fails', { charts: { status: 500 } }],
  ['the charts answer has no result', { charts: {} }],
  [
    'the charts answer leaves out a rendered chart in scope',
    {
      charts: [{ id: 12, form_data: { datasource: '6__table' } }],
      rendered: gridRendered,
    },
  ],
  [
    'a rendered chart in scope has no datasource',
    {
      charts: [
        { id: 11, form_data: {} },
        { id: 12, form_data: { datasource: '6__table' } },
      ],
    },
  ],
  [
    'a rendered chart in scope has a malformed datasource',
    {
      charts: [
        { id: 11, form_data: { datasource: 'table' } },
        { id: 12, form_data: { datasource: '6__table' } },
      ],
    },
  ],
  [
    'the rendered charts request fails',
    { charts: twoTabCharts, rendered: { status: 500 } },
  ],
  [
    'the rendered charts answer has no result',
    { charts: twoTabCharts, rendered: {} },
  ],
  [
    'the rendered charts answer is incomplete',
    {
      charts: twoTabCharts,
      rendered: { result: { rendered: [11], hidden: [12] } },
    },
  ],
  [
    'the limits answer has no datasets',
    {
      limits: {
        result: { global: span(365), dashboard: span(null), timezone: 'UTC' },
      },
    },
  ],
])(
  'when %s, the report time range shows the unavailable alert',
  async (_case, options) => {
    try {
      await renderLimitedTimeFilterReport({
        stored: 'Last month',
        limits: dashboardLimits([{ id: 6, days: 7 }]),
        ...(options as Partial<
          Parameters<typeof renderLimitedTimeFilterReport>[0]
        >),
      });

      expect(
        await screen.findByRole('button', { name: 'Retry' }),
      ).toBeInTheDocument();
      expect(
        screen.queryByTestId('time-range-trigger'),
      ).not.toBeInTheDocument();
    } finally {
      removeLimitedRoutes();
    }
  },
);

test.each([
  [5, true],
  [6, false],
])(
  'a dataset policy that failed to load on dataset %s makes the time range unavailable: %s',
  async (failedDataset, unavailable) => {
    const limits = dashboardLimits([
      { id: 5, days: 30 },
      { id: 6, days: 7 },
    ]);
    limits.result.datasets = limits.result.datasets.map(dataset =>
      dataset.id === failedDataset
        ? {
            ...dataset,
            policy: span(null),
            error: {
              message: 'Time range limits could not be verified.',
              error_type: 'TIME_RANGE_LIMIT_ERROR',
            },
          }
        : dataset,
    );
    try {
      await renderLimitedTimeFilterReport({
        stored: 'Last month',
        limits,
        charts: twoTabCharts,
      });

      if (unavailable) {
        expect(
          await screen.findByRole('button', { name: 'Retry' }),
        ).toBeInTheDocument();
      } else {
        expect(await screen.findByText('Longer than 30 days')).toBeVisible();
      }
    } finally {
      removeLimitedRoutes();
    }
  },
);

test('a scoped chart without a layout node or a charts row makes the time range unavailable', async () => {
  try {
    await renderLimitedTimeFilterReport({
      stored: 'Last month',
      limits: dashboardLimits([{ id: 5, days: 30 }], null),
      charts: [],
    });

    expect(
      await screen.findByRole('button', { name: 'Retry' }),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('time-range-trigger')).not.toBeInTheDocument();
    expect(screen.queryByText('No filter')).not.toBeInTheDocument();
  } finally {
    removeLimitedRoutes();
  }
});

test('a chart on a datasource that is not a table takes no dataset limit', async () => {
  try {
    await renderLimitedTimeFilterReport({
      stored: 'Last month',
      limits: dashboardLimits([{ id: 5, days: 7 }]),
      charts: [{ id: 11, form_data: { datasource: '5__query' } }],
    });

    await userEvent.click(await screen.findByTestId('time-range-trigger'));
    expect(
      await screen.findByText('Limit on this dashboard: up to 365 days'),
    ).toBeInTheDocument();
    expect(document.getElementById(LIMIT_ERROR_ID)).toBeNull();
  } finally {
    removeLimitedRoutes();
  }
});

test('a dashboard alert with both flags on keeps the plain time range picker', async () => {
  try {
    await renderLimitedTimeFilterReport({
      stored: TWO_YEARS,
      isReport: false,
    });

    await userEvent.click(await screen.findByTestId('time-range-trigger'));
    fireEvent.mouseDown(
      await screen.findByRole('combobox', { name: /^Range type(: |$)/ }),
    );
    expect(
      await screen.findByRole('option', { name: 'No filter' }),
    ).toBeInTheDocument();
    expect(document.getElementById(LIMIT_ERROR_ID)).toBeNull();
    expect(fetchMock.callHistory.calls('dashboard-limits')).toHaveLength(0);
  } finally {
    removeLimitedRoutes();
  }
});

test.each([
  ['with time range limits off', false],
  ['with an active rule the value keeps to', true],
])('a report time range edit saves %s', async (_case, limitsOn) => {
  if (!limitsOn) {
    mockedIsFeatureEnabled.mockImplementation(
      flag => flag !== FeatureFlag.TimeRangeLimits,
    );
  }
  fetchMock.put(
    'glob:*/api/v1/report/97',
    { id: 97, result: {} },
    { name: 'put-limited-report' },
  );
  try {
    await renderLimitedTimeFilterReport({ stored: TWO_YEARS });

    await userEvent.click(await screen.findByTestId('time-range-trigger'));
    const rangeType = await screen.findByRole('combobox', {
      name: /^Range type(: |$)/,
    });
    fireEvent.mouseDown(rangeType);
    await userEvent.click(await screen.findByRole('option', { name: 'Last' }));
    await userEvent.click(await screen.findByLabelText('Last month'));
    const apply = screen.getByRole('button', { name: 'Apply' });
    await waitFor(() => expect(apply).toBeEnabled());
    await userEvent.click(apply);
    await waitFor(() =>
      expect(document.getElementById(LIMIT_ERROR_ID)).toBeNull(),
    );

    const save = screen.getByRole('button', { name: /save/i });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('put-limited-report')).toHaveLength(1),
    );
    const body = JSON.parse(
      fetchMock.callHistory.calls('put-limited-report')[0].options
        .body as string,
    );
    expect(body.extra.dashboard.nativeFilters).toEqual([
      expect.objectContaining({ filterValues: ['Last month'] }),
    ]);
    expect(fetchMock.callHistory.calls('dashboard-limits').length > 0).toBe(
      limitsOn,
    );
  } finally {
    removeLimitedRoutes();
  }
});

test('two report time filters get their own picker names', async () => {
  mockedIsFeatureEnabled.mockImplementation(
    flag => flag !== FeatureFlag.TimeRangeLimits,
  );
  try {
    await renderLimitedTimeFilterReport({
      stored: ['Last month', 'Last month'],
      filters: [
        limitedTimeFilter,
        { ...limitedTimeFilter, id: 'NATIVE_FILTER-time2', name: 'Time 2' },
      ],
    });

    await waitFor(() =>
      expect(screen.getAllByTestId('time-range-trigger')).toHaveLength(2),
    );
    const described = Array.from(
      document.querySelectorAll('[aria-describedby^="date-label-"]'),
    ).map(element => element.getAttribute('aria-describedby'));
    expect(described).toEqual([
      'date-label-NATIVE_FILTER-time',
      'date-label-NATIVE_FILTER-time2',
    ]);
  } finally {
    removeLimitedRoutes();
  }
});

test('with both flags off, repeated save errors under different fields all stay', async () => {
  mockedIsFeatureEnabled.mockImplementation(
    flag =>
      flag !== FeatureFlag.TimeRangeLimits &&
      flag !== FeatureFlag.AlertReportsFilter,
  );
  fetchMock.put(
    'glob:*/api/v1/report/97',
    {
      status: 422,
      body: {
        message: {
          name: ['Field is required.'],
          crontab: ['Field is required.'],
        },
      },
    },
    { name: 'put-limited-report' },
  );
  try {
    fetchMock.get(
      'glob:*/api/v1/report/97',
      { result: { ...generateMockPayload(true), id: 97, type: 'Report' } },
      { name: 'get-limited-report' },
    );
    render(
      <AlertReportModal
        {...generateMockedProps(true, true)}
        alert={{ ...validAlert, id: 97 }}
      />,
      { useRedux: true, initialState: { user: adminUser } },
    );
    const save = screen.getByRole('button', { name: /save/i });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);

    expect(
      await screen.findByText('Field is required. Field is required.'),
    ).toBeVisible();
  } finally {
    removeLimitedRoutes();
  }
});

test('a refused report save shows the time range reason in plain words', async () => {
  fetchMock.put(
    'glob:*/api/v1/report/97',
    {
      status: 422,
      body: {
        message: {
          extra: ["Range can't be longer than 365 days. This one is 730 days."],
        },
      },
    },
    { name: 'put-limited-report' },
  );
  const addDangerToast = jest.fn();
  try {
    fetchMock.get(
      'glob:*/api/v1/report/97',
      { result: { ...generateMockPayload(true), id: 97, type: 'Report' } },
      { name: 'get-limited-report' },
    );
    render(
      <AlertReportModal
        {...generateMockedProps(true, true)}
        addDangerToast={addDangerToast}
        alert={{ ...validAlert, id: 97 }}
      />,
      { useRedux: true, initialState: { user: adminUser } },
    );
    const save = screen.getByRole('button', { name: /save/i });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);

    expect(
      await screen.findByText('Could not save this schedule'),
    ).toBeVisible();
    expect(
      screen.getByText(
        "Range can't be longer than 365 days. This one is 730 days.",
      ),
    ).toBeVisible();
    expect(screen.queryByText(/"extra"/)).not.toBeInTheDocument();
    expect(screen.queryByText(/fetching/i)).not.toBeInTheDocument();
    expect(addDangerToast).not.toHaveBeenCalled();
  } finally {
    removeLimitedRoutes();
  }
});

test('does not show general errors when a new alert opens', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  await waitFor(() => {
    expect(screen.getByRole('button', { name: /add/i })).toBeDisabled();
  });
  const nameInput = screen.getByPlaceholderText(/enter alert name/i);
  expect(screen.queryByText('Alert name is required')).not.toBeInTheDocument();
  expect(
    screen.queryByText('At least one editor is required'),
  ).not.toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(nameInput).not.toHaveAttribute('aria-invalid');
  expect(nameInput).not.toHaveAttribute('aria-describedby');
});

test('does not show general errors when a new report opens', async () => {
  render(<AlertReportModal {...generateMockedProps(true, false, false)} />, {
    useRedux: true,
  });
  await waitFor(() => {
    expect(screen.getByRole('button', { name: /add/i })).toBeDisabled();
  });
  const nameInput = screen.getByPlaceholderText(/enter report name/i);
  expect(screen.queryByText('Report name is required')).not.toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(nameInput).not.toHaveAttribute('aria-invalid');
  expect(nameInput).not.toHaveAttribute('aria-describedby');
});

test('identifies a missing alert name after the name field is blurred', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  const nameInput = screen.getByPlaceholderText(/enter alert name/i);
  await userEvent.click(nameInput);
  await userEvent.tab();

  const error = await screen.findByText('Alert name is required');
  expect(error).toHaveAttribute('role', 'alert');
  expect(nameInput).toHaveAttribute('aria-invalid', 'true');
  expect(nameInput).toHaveAttribute('aria-describedby', error.id);
  expect(
    screen.queryByText('At least one editor is required'),
  ).not.toBeInTheDocument();

  await userEvent.type(nameInput, 'My alert');
  await waitFor(() => {
    expect(
      screen.queryByText('Alert name is required'),
    ).not.toBeInTheDocument();
  });
  expect(nameInput).not.toHaveAttribute('aria-invalid');
  expect(nameInput).not.toHaveAttribute('aria-describedby');
});

test('does not flash a name error while typing the first character', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  await waitFor(() => {
    expect(screen.getByRole('button', { name: /add/i })).toBeDisabled();
  });
  const nameInput = screen.getByPlaceholderText(/enter alert name/i);

  // Records every node added to the DOM, so an error that renders for a
  // single commit and is removed by the next one is still caught.
  const addedText: string[] = [];
  const observer = new MutationObserver(mutations => {
    mutations.forEach(mutation =>
      mutation.addedNodes.forEach(node => {
        addedText.push(node.textContent ?? '');
      }),
    );
  });
  observer.observe(document.body, { childList: true, subtree: true });

  await userEvent.type(nameInput, 'M');
  await waitFor(() => expect(nameInput).toHaveValue('M'));
  observer.takeRecords().forEach(mutation =>
    mutation.addedNodes.forEach(node => {
      addedText.push(node.textContent ?? '');
    }),
  );
  observer.disconnect();

  expect(addedText.some(text => text.includes('Alert name is required'))).toBe(
    false,
  );
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(nameInput).not.toHaveAttribute('aria-invalid');
});

test('identifies missing editors after the pre-filled editor is removed', async () => {
  render(<AlertReportModal {...generateMockedProps(false, false, false)} />, {
    useRedux: true,
  });
  await waitFor(() => {
    expect(screen.getByRole('button', { name: /add/i })).toBeDisabled();
  });
  expect(
    screen.queryByText('At least one editor is required'),
  ).not.toBeInTheDocument();

  await removeFirstAsyncSelectValue('editors-select');

  const error = await screen.findByText('At least one editor is required');
  expect(error).toHaveAttribute('role', 'alert');
  const editors = screen.getByRole('combobox', { name: 'Editors' });
  expect(editors).toHaveAttribute('aria-invalid', 'true');
  expect(editors).toHaveAttribute('aria-describedby', error.id);
});

test('identifies a cleared name on an existing alert', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await waitFor(() => {
    expect(
      screen.queryAllByRole('img', { name: /check-circle/i }),
    ).toHaveLength(5);
  });
  const nameInput = screen.getByPlaceholderText(/enter alert name/i);
  await userEvent.clear(nameInput);

  const error = await screen.findByText('Alert name is required');
  expect(nameInput).toHaveAttribute('aria-describedby', error.id);
});

test('does not identify errors on a valid alert being edited', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await waitFor(() => {
    expect(
      screen.queryAllByRole('img', { name: /check-circle/i }),
    ).toHaveLength(5);
  });
  expect(screen.queryByText('Alert name is required')).not.toBeInTheDocument();
  expect(
    screen.queryByText('At least one editor is required'),
  ).not.toBeInTheDocument();
  expect(screen.getByPlaceholderText(/enter alert name/i)).not.toHaveAttribute(
    'aria-invalid',
  );
});

test('identifies missing editors on the editors select', async () => {
  render(<AlertReportModal {...generateMockedProps(false, true, false)} />, {
    useRedux: true,
  });
  await waitFor(() => {
    expect(
      screen.queryAllByRole('img', { name: /check-circle/i }),
    ).toHaveLength(5);
  });

  await removeFirstAsyncSelectValue('editors-select');

  const error = await screen.findByText('At least one editor is required');
  expect(error).toHaveAttribute('role', 'alert');
  const editors = screen.getByRole('combobox', { name: 'Editors' });
  expect(editors).toHaveAttribute('aria-invalid', 'true');
  expect(editors).toHaveAttribute('aria-describedby', error.id);
});

test('clearing a deleted anchor also drops it from activeTabs on save', async () => {
  // The backend refuses the whole edit with "Invalid tab ids" when a deleted
  // id is saved back in activeTabs, and the modal has no control for it.
  const staleAnchor = JSON.stringify(['TAB-abc', 'TAB-missing']);
  setupAnchorMocks(
    {},
    staleAnchor,
    {
      all_tabs: { 'TAB-abc': 'Tab ABC' },
      tab_tree: [{ title: 'Tab ABC', value: 'TAB-abc' }],
    },
    ['TAB-abc', 'TAB-missing'],
  );
  fetchMock.put(
    'glob:*/api/v1/report/1',
    { id: 1, result: {} },
    { name: 'put-active-tabs' },
  );

  try {
    render(<AlertReportModal {...generateMockedProps(true, true)} />, {
      useRedux: true,
    });

    await userEvent.click(screen.getByTestId('contents-panel'));
    await screen.findByText(/test dashboard/i);

    await waitFor(
      () => {
        expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
      },
      { timeout: 10000 },
    );
    await userEvent.click(screen.getByRole('button', { name: /save/i }));

    // Match the PUT by URL, not by route name: an earlier test leaves another
    // route registered on the same glob, which would answer this call instead.
    const reportPuts = () =>
      fetchMock.callHistory
        .calls()
        .filter(
          call =>
            String(call.options?.method).toUpperCase() === 'PUT' &&
            call.url.includes('/api/v1/report/1'),
        );

    await waitFor(() => {
      expect(reportPuts().length).toBeGreaterThan(0);
    });

    const calls = reportPuts();
    const body = JSON.parse(calls[calls.length - 1].options.body as string);

    expect(body.extra.dashboard.activeTabs).not.toContain('TAB-missing');
  } finally {
    fetchMock.removeRoute('put-active-tabs');
    restoreAnchorMocks();
  }
});

// --------------- "All Tabs" must cover nested sub-tabs ------------------

const reportPutEndpoint = 'glob:*/api/v1/report/1';

// A dashboard whose first top-level tab holds nested sub-tabs, one of which
// nests a further level. ``all_tabs`` is flat and complete (the API registers
// every TAB node); ``tab_tree`` carries the same ids nested under ``children``.
const nestedTabsResponse = {
  result: {
    all_tabs: {
      TAB_GAMES: 'Games',
      TAB_TOP_GAMES: 'Top Games',
      TAB_OTHER_GAMES: 'Other Games',
      TAB_DEEP: 'Deep',
      TAB_DEEP_COUNT: 'Deep Count',
      TAB_SUMMARY: 'Summary',
    },
    tab_tree: [
      {
        title: 'Games',
        value: 'TAB_GAMES',
        children: [
          { title: 'Top Games', value: 'TAB_TOP_GAMES' },
          { title: 'Other Games', value: 'TAB_OTHER_GAMES' },
          {
            title: 'Deep',
            value: 'TAB_DEEP',
            children: [{ title: 'Deep Count', value: 'TAB_DEEP_COUNT' }],
          },
        ],
      },
      { title: 'Summary', value: 'TAB_SUMMARY' },
    ],
    native_filters: {},
  },
};

test('"All Tabs" anchors every tab including nested sub-tabs', async () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, nestedTabsResponse, { name: tabsEndpoint });
  fetchMock.put(
    reportPutEndpoint,
    { id: 1, result: {} },
    { name: 'put-all-tabs-nested' },
  );

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  await waitFor(
    () =>
      expect(fetchMock.callHistory.calls(tabsEndpoint).length).toBeGreaterThan(
        0,
      ),
    { timeout: 5000 },
  );
  // The picker only renders once the dashboard content type is resolved.
  await waitFor(() => {
    expect(screen.getAllByText(/select tab/i)).toHaveLength(1);
  });

  // Open the tab tree and pick the aggregate option.
  const treeSelect = document.querySelector('.ant-tree-select') as HTMLElement;
  expect(treeSelect).toBeInTheDocument();
  await waitFor(() =>
    expect(treeSelect).not.toHaveClass('ant-select-disabled'),
  );
  fireEvent.mouseDown(treeSelect);
  await userEvent.click(await screen.findByText('All Tabs'));

  await waitFor(() => {
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
  });
  await userEvent.click(screen.getByRole('button', { name: /save/i }));

  // Filter the saved request by URL + method rather than by route name:
  // earlier tests leave their own PUT routes on this URL registered, and
  // fetch-mock serves whichever was registered first.
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(reportPutEndpoint, { method: 'PUT' }).length,
    ).toBeGreaterThan(0),
  );

  const calls = fetchMock.callHistory.calls(reportPutEndpoint, {
    method: 'PUT',
  });
  const body = JSON.parse(calls[calls.length - 1].options.body as string);

  // The backend renders exactly one screenshot per anchor and does not expand
  // a parent into its sub-tabs, so every nested id has to be in this list or
  // its content is never delivered. Depth-first: parent before its children.
  expect(JSON.parse(body.extra.dashboard.anchor)).toEqual([
    'TAB_GAMES',
    'TAB_TOP_GAMES',
    'TAB_OTHER_GAMES',
    'TAB_DEEP',
    'TAB_DEEP_COUNT',
    'TAB_SUMMARY',
  ]);

  fetchMock.removeRoute('put-all-tabs-nested');
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    { result: { all_tabs: {}, tab_tree: [] } },
    { name: tabsEndpoint },
  );
});

test('"All Tabs" is offered when a single top-level tab holds sub-tabs', async () => {
  // Counting only top-level tabs hid the option entirely for this shape, even
  // though the dashboard really has three deliverable tabs.
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    {
      result: {
        all_tabs: {
          TAB_ONLY: 'Only',
          TAB_FIRST: 'First',
          TAB_SECOND: 'Second',
        },
        tab_tree: [
          {
            title: 'Only',
            value: 'TAB_ONLY',
            children: [
              { title: 'First', value: 'TAB_FIRST' },
              { title: 'Second', value: 'TAB_SECOND' },
            ],
          },
        ],
        native_filters: {},
      },
    },
    { name: tabsEndpoint },
  );
  fetchMock.put(
    reportPutEndpoint,
    { id: 1, result: {} },
    { name: 'put-single-top-level' },
  );

  render(<AlertReportModal {...generateMockedProps(true, true)} />, {
    useRedux: true,
  });

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  await waitFor(() => {
    expect(screen.getAllByText(/select tab/i)).toHaveLength(1);
  });

  const treeSelect = document.querySelector('.ant-tree-select') as HTMLElement;
  await waitFor(() =>
    expect(treeSelect).not.toHaveClass('ant-select-disabled'),
  );
  fireEvent.mouseDown(treeSelect);
  await userEvent.click(await screen.findByText('All Tabs'));

  await waitFor(() => {
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled();
  });
  await userEvent.click(screen.getByRole('button', { name: /save/i }));

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(reportPutEndpoint, { method: 'PUT' }).length,
    ).toBeGreaterThan(0),
  );

  const calls = fetchMock.callHistory.calls(reportPutEndpoint, {
    method: 'PUT',
  });
  const body = JSON.parse(calls[calls.length - 1].options.body as string);
  expect(JSON.parse(body.extra.dashboard.anchor)).toEqual([
    'TAB_ONLY',
    'TAB_FIRST',
    'TAB_SECOND',
  ]);

  fetchMock.removeRoute('put-single-top-level');
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    { result: { all_tabs: {}, tab_tree: [] } },
    { name: tabsEndpoint },
  );
});

// A report saved before nested sub-tabs were collected holds the top-level ids
// alone in its anchor. Reopening it has to land on the expanded list, or the
// picker shows a raw value and re-saving keeps the nested tabs out.
// Ids 102/103: 1-9 already carry module-level fixtures, and fetch-mock serves
// whichever route for a URL was registered first.
const LEGACY_ALL_TABS_REPORT = 'glob:*/api/v1/report/102';
const PARTIAL_ANCHOR_REPORT = 'glob:*/api/v1/report/103';

const savedReportResult = (id: number, anchor: string[]) => ({
  result: {
    ...generateMockPayload(true),
    id,
    type: 'Report',
    extra: { dashboard: { anchor: JSON.stringify(anchor), nativeFilters: [] } },
  },
});

const openSavedReport = async (id: number) => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(tabsEndpoint, nestedTabsResponse, { name: tabsEndpoint });

  render(
    <AlertReportModal
      {...generateMockedProps(true, true)}
      alert={{ ...validAlert, id }}
    />,
    { useRedux: true },
  );

  await userEvent.click(screen.getByTestId('contents-panel'));
  await screen.findByText(/test dashboard/i);
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(tabsEndpoint).length).toBeGreaterThan(0),
  );
};

const saveAndReadAnchor = async (endpoint: string) => {
  await waitFor(() =>
    expect(screen.getByRole('button', { name: /save/i })).toBeEnabled(),
  );
  await userEvent.click(screen.getByRole('button', { name: /save/i }));

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(endpoint, { method: 'PUT' }).length,
    ).toBeGreaterThan(0),
  );

  const calls = fetchMock.callHistory.calls(endpoint, { method: 'PUT' });
  const body = JSON.parse(calls[calls.length - 1].options.body as string);
  return JSON.parse(body.extra.dashboard.anchor);
};

const restoreEmptyTabsEndpoint = () => {
  fetchMock.removeRoute(tabsEndpoint);
  fetchMock.get(
    tabsEndpoint,
    { result: { all_tabs: {}, tab_tree: [] } },
    { name: tabsEndpoint },
  );
};

test('reopening a legacy "All Tabs" report carries it onto the nested tabs', async () => {
  fetchMock.get(
    LEGACY_ALL_TABS_REPORT,
    savedReportResult(102, ['TAB_GAMES', 'TAB_SUMMARY']),
    { name: 'get-legacy-all-tabs' },
  );
  fetchMock.put(
    LEGACY_ALL_TABS_REPORT,
    { id: 102, result: {} },
    { name: 'put-legacy-all-tabs' },
  );

  await openSavedReport(102);

  // The picker resolves the option again rather than showing a raw value.
  await waitFor(() =>
    expect(
      document.querySelector(selectedValueSelector('All Tabs')),
    ).toBeInTheDocument(),
  );

  expect(await saveAndReadAnchor(LEGACY_ALL_TABS_REPORT)).toEqual([
    'TAB_GAMES',
    'TAB_TOP_GAMES',
    'TAB_OTHER_GAMES',
    'TAB_DEEP',
    'TAB_DEEP_COUNT',
    'TAB_SUMMARY',
  ]);

  fetchMock.removeRoute('get-legacy-all-tabs');
  fetchMock.removeRoute('put-legacy-all-tabs');
  restoreEmptyTabsEndpoint();
});

test('an anchor naming some of the tabs is left as it was saved', async () => {
  // Only the exact legacy "All Tabs" list is carried over; a deliberate
  // selection of a few tabs must survive a reopen untouched.
  fetchMock.get(PARTIAL_ANCHOR_REPORT, savedReportResult(103, ['TAB_GAMES']), {
    name: 'get-partial-anchor',
  });
  fetchMock.put(
    PARTIAL_ANCHOR_REPORT,
    { id: 103, result: {} },
    { name: 'put-partial-anchor' },
  );

  await openSavedReport(103);

  expect(await saveAndReadAnchor(PARTIAL_ANCHOR_REPORT)).toEqual(['TAB_GAMES']);

  fetchMock.removeRoute('get-partial-anchor');
  fetchMock.removeRoute('put-partial-anchor');
  restoreEmptyTabsEndpoint();
});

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
import type React from 'react';
import type { ToastProps } from 'src/components/MessageToasts/withToasts';
import fetchMock from 'fetch-mock';
import {
  render,
  screen,
  fireEvent,
  waitFor,
  createStore,
} from 'spec/helpers/testing-library';
import { Provider } from 'react-redux';
import { MemoryRouter } from 'react-router-dom';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import { addTranslation } from '@apache-superset/core/translation';
import AlertListComponent from 'src/pages/AlertReportList';
import { SubjectType } from 'src/types/Subject';
import getBootstrapData from 'src/utils/getBootstrapData';
import {
  LAPTOP_CONTAINER_WIDTH,
  getColumnWidthTotal,
  getPinnedEndHeaders,
  mockListViewContainerWidth,
} from 'spec/helpers/listViewColumnWidths';

jest.mock('src/utils/getBootstrapData', () => ({
  __esModule: true,
  default: jest.fn(() => ({
    common: {
      conf: {},
      feature_flags: {},
      user_subjects: [1],
    },
  })),
}));

// Mock withToasts HOC to inject default toast functions while preserving explicit test spies passed via props
jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: (Component: React.ComponentType<ToastProps>) =>
    function MockWithToasts(props: Partial<ToastProps>) {
      return (
        <Component
          addDangerToast={jest.fn()}
          addSuccessToast={jest.fn()}
          addInfoToast={jest.fn()}
          addWarningToast={jest.fn()}
          {...props}
        />
      );
    },
}));

const mockGetBootstrapData = getBootstrapData as jest.MockedFunction<
  typeof getBootstrapData
>;

const mockBootstrapData = (userSubjects: number[]) =>
  ({
    common: {
      conf: {},
      feature_flags: {},
      user_subjects: userSubjects,
    },
  }) as ReturnType<typeof getBootstrapData>;

jest.setTimeout(30000);

const AlertList = AlertListComponent as unknown as React.FC<
  Record<string, any>
>;

// -- Mock data (IDs start at 1 to avoid the `if (data?.id)` falsy guard) --

const EDITORS = [
  { id: 1, label: 'Admin User', type: SubjectType.User },
  { id: 2, label: 'Data Analyst', type: SubjectType.User },
];

const mockAlerts = [
  {
    id: 1,
    name: 'Weekly Sales Alert',
    active: true,
    last_state: 'Success',
    type: 'Alert',
    recipients: [{ id: 1, type: 'Email' }],
    editors: [EDITORS[0]],
    changed_by: { id: 1, first_name: 'Admin', last_name: 'User' },
    changed_on_delta_humanized: '1 day ago',
    created_by: { id: 1, first_name: 'Admin', last_name: 'User' },
    created_on: new Date().toISOString(),
    last_eval_dttm: Date.now(),
    crontab: '0 9 * * 1',
    crontab_humanized: 'Every Monday at 09:00',
    timezone: 'UTC',
  },
  {
    id: 2,
    name: 'Daily Error Alert',
    active: true,
    last_state: 'Error',
    type: 'Alert',
    recipients: [{ id: 2, type: 'Slack' }],
    editors: [EDITORS[1]],
    changed_by: { id: 2, first_name: 'Data', last_name: 'Analyst' },
    changed_on_delta_humanized: '2 days ago',
    created_by: { id: 2, first_name: 'Data', last_name: 'Analyst' },
    created_on: new Date().toISOString(),
    last_eval_dttm: Date.now(),
    crontab: '0 8 * * *',
    crontab_humanized: 'Every day at 08:00',
    timezone: 'US/Pacific',
  },
  {
    id: 3,
    name: 'Monthly Revenue Alert',
    active: false,
    last_state: 'Working',
    type: 'Alert',
    recipients: [{ id: 3, type: 'Email' }],
    editors: [EDITORS[0]],
    changed_by: { id: 1, first_name: 'Admin', last_name: 'User' },
    changed_on_delta_humanized: '5 days ago',
    created_by: { id: 1, first_name: 'Admin', last_name: 'User' },
    created_on: new Date().toISOString(),
    last_eval_dttm: Date.now(),
    crontab: '0 0 1 * *',
    crontab_humanized: 'First day of the month',
    timezone: 'UTC',
  },
];

const mockReports = [
  {
    id: 10,
    name: 'Weekly Dashboard Report',
    active: true,
    last_state: 'Success',
    type: 'Report',
    recipients: [{ id: 10, type: 'Email' }],
    editors: [EDITORS[0]],
    changed_by: { id: 1, first_name: 'Admin', last_name: 'User' },
    changed_on_delta_humanized: '1 day ago',
    created_by: { id: 1, first_name: 'Admin', last_name: 'User' },
    created_on: new Date().toISOString(),
    last_eval_dttm: Date.now(),
    crontab: '0 9 * * 1',
    crontab_humanized: 'Every Monday at 09:00',
    timezone: 'UTC',
  },
  {
    id: 11,
    name: 'Monthly KPI Report',
    active: false,
    last_state: 'Not triggered',
    type: 'Report',
    recipients: [{ id: 11, type: 'Slack' }],
    editors: [EDITORS[0]],
    changed_by: { id: 1, first_name: 'Admin', last_name: 'User' },
    changed_on_delta_humanized: '3 days ago',
    created_by: { id: 1, first_name: 'Admin', last_name: 'User' },
    created_on: new Date().toISOString(),
    last_eval_dttm: Date.now(),
    crontab: '0 0 1 * *',
    crontab_humanized: 'First day of the month',
    timezone: 'UTC',
  },
];

const mockUser = {
  userId: 1,
  firstName: 'Admin',
  lastName: 'User',
};

// -- API endpoints (named for cleanup) --

const ENDPOINTS = {
  LIST: 'glob:*/api/v1/report/?*',
  INFO: 'glob:*/api/v1/report/_info*',
  SINGLE: 'glob:*/api/v1/report/*',
  EDITORS: 'glob:*/api/v1/report/related/editors*',
  CREATED_BY: 'glob:*/api/v1/report/related/created_by*',
  CHANGED_BY: 'glob:*/api/v1/report/related/changed_by*',
};

// -- Render helper --

const renderAlertList = (props: Record<string, any> = {}) => {
  const store = createStore();
  return render(
    <Provider store={store}>
      <MemoryRouter>
        <QueryParamProvider adapter={ReactRouter5Adapter}>
          <AlertList user={mockUser} {...props} />
        </QueryParamProvider>
      </MemoryRouter>
    </Provider>,
  );
};

// -- Dynamic list endpoint: returns alerts or reports based on URL filter --

const setupMocks = (
  permissions: string[] = ['can_read', 'can_write'],
  listData?: typeof mockAlerts,
) => {
  fetchMock.get(ENDPOINTS.INFO, { permissions }, { name: 'info' });

  fetchMock.get(
    ENDPOINTS.LIST,
    ({ url }: any) => {
      if (listData) {
        return {
          result: listData,
          count: listData.length,
          ids: listData.map(a => a.id),
        };
      }
      const data = url.includes('value:Report') ? mockReports : mockAlerts;
      return { result: data, count: data.length, ids: data.map(a => a.id) };
    },
    { name: 'list' },
  );

  fetchMock.get(
    ENDPOINTS.EDITORS,
    {
      result: EDITORS.map(editor => ({
        value: editor.id,
        text: editor.label,
        extra: { type: editor.type },
      })),
      count: EDITORS.length,
    },
    { name: 'editors' },
  );

  fetchMock.get(ENDPOINTS.CREATED_BY, { result: [] }, { name: 'created-by' });

  fetchMock.get(
    ENDPOINTS.CHANGED_BY,
    { result: [], count: 0 },
    { name: 'changed-by' },
  );

  fetchMock.put(
    ENDPOINTS.SINGLE,
    { result: { ...mockAlerts[0], active: false } },
    { name: 'put-alert' },
  );

  fetchMock.delete(ENDPOINTS.SINGLE, {}, { name: 'delete-alert' });

  fetchMock.delete(
    ENDPOINTS.LIST,
    { message: 'Deleted' },
    { name: 'delete-bulk' },
  );
};

// -- Setup / teardown --

beforeEach(() => {
  mockGetBootstrapData.mockReturnValue(mockBootstrapData([1]));
  fetchMock.removeRoutes().clearHistory();
  setupMocks();
  addTranslation('Alert "%(alertName)s" triggered successfully', [
    'Alert "%(alertName)s" triggered successfully [L10N]',
  ]);
  addTranslation('Report "%(alertName)s" triggered successfully', [
    'Report "%(alertName)s" triggered successfully [L10N]',
  ]);
  addTranslation('Failed to trigger alert "%(alertName)s": %(error)s', [
    'Failed to trigger alert "%(alertName)s": %(error)s [L10N]',
  ]);
  addTranslation('Failed to trigger report "%(alertName)s": %(error)s', [
    'Failed to trigger report "%(alertName)s": %(error)s [L10N]',
  ]);
});

afterEach(() => {
  fetchMock.removeRoutes().clearHistory();
});

// -- Tests --

test('loads rows from API and renders alert names, status, and actions', async () => {
  renderAlertList();

  // All 3 alert names appear
  await screen.findByText('Weekly Sales Alert');
  expect(screen.getByText('Daily Error Alert')).toBeInTheDocument();
  expect(screen.getByText('Monthly Revenue Alert')).toBeInTheDocument();

  // Active switches rendered for each row
  const switches = screen.getAllByRole('switch');
  expect(switches).toHaveLength(3);

  // Delete actions present for alerts where subject id 1 is an editor.
  const deleteButtons = screen.getAllByTestId('delete-action');
  expect(deleteButtons.length).toBeGreaterThanOrEqual(2);

  // Column headers
  expect(screen.getByTitle('Last run')).toBeInTheDocument();
  expect(
    screen.getByRole('columnheader', { name: /name/i }),
  ).toBeInTheDocument();
  expect(screen.getByTitle('Schedule')).toBeInTheDocument();
  expect(screen.getByTitle('Active')).toBeInTheDocument();
  expect(screen.getByTitle('Actions')).toBeInTheDocument();

  // API was called with Alert filter
  const listCalls = fetchMock.callHistory.calls('list');
  expect(listCalls.length).toBeGreaterThanOrEqual(1);
  expect(listCalls[0].url).toContain('value:Alert');
});

test('toggle active sends PUT and updates switch state', async () => {
  renderAlertList();
  await screen.findByText('Weekly Sales Alert');

  const switches = screen.getAllByRole('switch');
  // First switch is for alert id=1 (owned by user, active: true)
  expect(switches[0]).toBeChecked();

  fireEvent.click(switches[0]);

  // PUT called with active=false
  await waitFor(() => {
    const putCalls = fetchMock.callHistory.calls('put-alert');
    expect(putCalls).toHaveLength(1);
  });

  const putCalls = fetchMock.callHistory.calls('put-alert');
  const body = JSON.parse(putCalls[0].options.body as string);
  expect(body.active).toBe(false);
  expect(putCalls[0].url).toContain('/report/1');
});

test('toggle active rolls back on failed update', async () => {
  renderAlertList();
  await screen.findByText('Weekly Sales Alert');

  // Replace PUT with 500 error
  fetchMock.removeRoute('put-alert');
  fetchMock.put(ENDPOINTS.SINGLE, 500, { name: 'put-fail' });

  const switches = screen.getAllByRole('switch');
  expect(switches[0]).toBeChecked();

  fireEvent.click(switches[0]);

  // PUT was attempted
  await waitFor(() => {
    expect(fetchMock.callHistory.calls('put-fail')).toHaveLength(1);
  });

  // Switch rolls back to checked (server rejected)
  await waitFor(() => {
    expect(switches[0]).toBeChecked();
  });
});

test('switching to Reports refetches and renders only report rows', async () => {
  // Render alerts mode first
  const { unmount } = renderAlertList();
  await screen.findByText('Weekly Sales Alert');
  unmount();

  // Render reports mode
  fetchMock.clearHistory();
  renderAlertList({ isReportEnabled: true });

  await screen.findByText('Weekly Dashboard Report');
  expect(screen.getByText('Monthly KPI Report')).toBeInTheDocument();

  // Alert names should not appear
  expect(screen.queryByText('Weekly Sales Alert')).not.toBeInTheDocument();
  expect(screen.queryByText('Daily Error Alert')).not.toBeInTheDocument();

  // API called with Report filter
  const listCalls = fetchMock.callHistory.calls('list');
  expect(listCalls.length).toBeGreaterThanOrEqual(1);
  const reportCall = listCalls.find((c: any) => c.url.includes('value:Report'));
  expect(reportCall).toBeDefined();
});

test('delete removes row after confirmation', async () => {
  // Track deletions so the GET mock reflects them on refetch
  const deletedIds = new Set<number>();
  fetchMock.removeRoute('list');
  fetchMock.get(
    ENDPOINTS.LIST,
    (_callLog: any) => {
      const remaining = mockAlerts.filter(a => !deletedIds.has(a.id));
      return {
        result: remaining,
        count: remaining.length,
        ids: remaining.map(a => a.id),
      };
    },
    { name: 'list' },
  );

  // Override DELETE to mark the alert as deleted before returning
  fetchMock.removeRoute('delete-alert');
  fetchMock.delete(
    ENDPOINTS.SINGLE,
    ({ url }: any) => {
      const match = url.match(/\/report\/(\d+)/);
      if (match) deletedIds.add(Number(match[1]));
      return {};
    },
    { name: 'delete-alert' },
  );

  renderAlertList();
  await screen.findByText('Weekly Sales Alert');

  // Click delete on first owned alert
  const deleteButtons = screen.getAllByTestId('delete-action');
  fireEvent.click(deleteButtons[0]);

  // Confirm in delete modal
  const deleteInput = await screen.findByTestId('delete-modal-input');
  fireEvent.change(deleteInput, { target: { value: 'DELETE' } });
  const confirmButton = await screen.findByTestId('modal-confirm-button');
  fireEvent.click(confirmButton);

  // Row disappears after refetch
  await waitFor(() => {
    expect(screen.queryByText('Weekly Sales Alert')).not.toBeInTheDocument();
  });

  // Other alerts remain
  expect(screen.getByText('Daily Error Alert')).toBeInTheDocument();
});

test('delete failure leaves row visible', async () => {
  // Replace DELETE with 500
  fetchMock.removeRoute('delete-alert');
  fetchMock.delete(ENDPOINTS.SINGLE, 500, { name: 'delete-fail' });

  renderAlertList();
  await screen.findByText('Weekly Sales Alert');

  const deleteButtons = screen.getAllByTestId('delete-action');
  fireEvent.click(deleteButtons[0]);

  const deleteInput = await screen.findByTestId('delete-modal-input');
  fireEvent.change(deleteInput, { target: { value: 'DELETE' } });
  const confirmButton = await screen.findByTestId('modal-confirm-button');
  fireEvent.click(confirmButton);

  await waitFor(() => {
    expect(fetchMock.callHistory.calls('delete-fail')).toHaveLength(1);
  });

  // Row stays visible
  expect(screen.getByText('Weekly Sales Alert')).toBeInTheDocument();
});

test('bulk select shows selected count and enables bulk actions after row selection', async () => {
  renderAlertList();
  await screen.findByText('Weekly Sales Alert');

  // Bulk select controls not visible initially
  expect(screen.queryByTestId('bulk-select-controls')).not.toBeInTheDocument();

  // Toggle bulk select
  const bulkSelectButton = screen.getByTestId('bulk-select-toggle');
  fireEvent.click(bulkSelectButton);

  // Controls appear with "0 Selected" text
  await screen.findByTestId('bulk-select-controls');
  expect(screen.getByTestId('bulk-select-copy')).toHaveTextContent(
    '0 Selected',
  );

  // Deselect-all and action button not yet visible (nothing selected)
  expect(
    screen.queryByTestId('bulk-select-deselect-all'),
  ).not.toBeInTheDocument();

  // Select all rows via checkboxes that appear in bulk mode
  const checkboxes = screen.getAllByRole('checkbox');
  // First checkbox is the header "select all" toggle
  fireEvent.click(checkboxes[0]);

  // Bulk action button and deselect-all appear after selection
  await waitFor(() => {
    expect(screen.getByTestId('bulk-select-action')).toBeInTheDocument();
  });
  expect(screen.getByTestId('bulk-select-deselect-all')).toBeInTheDocument();
  expect(screen.getByTestId('bulk-select-copy')).toHaveTextContent(
    '3 Selected',
  );
});

test('read-only users do not see delete and bulk select controls', async () => {
  mockGetBootstrapData.mockReturnValue(mockBootstrapData([]));
  fetchMock.removeRoutes().clearHistory();
  setupMocks(['can_read']); // no can_write

  const readOnlyUser = {
    userId: 99,
    firstName: 'Read',
    lastName: 'Only',
  };

  const store = createStore();

  render(
    <Provider store={store}>
      <MemoryRouter>
        <QueryParamProvider adapter={ReactRouter5Adapter}>
          <AlertList user={readOnlyUser} />
        </QueryParamProvider>
      </MemoryRouter>
    </Provider>,
  );

  await screen.findByText('Weekly Sales Alert');

  // No delete action buttons
  expect(screen.queryAllByTestId('delete-action')).toHaveLength(0);

  // No bulk select toggle
  expect(screen.queryByTestId('bulk-select-toggle')).not.toBeInTheDocument();

  // Switches are all disabled because user 99 is not an editor of any alert.
  const switches = screen.getAllByRole('switch');
  switches.forEach(sw => {
    expect(sw).toBeDisabled();
  });
});

test('empty API result shows empty state', async () => {
  fetchMock.removeRoutes().clearHistory();
  setupMocks(['can_read', 'can_write'], []);

  renderAlertList();

  expect(await screen.findByText(/no alerts yet/i)).toBeInTheDocument();
});

test('trigger-now action calls execute API for owned alert', async () => {
  fetchMock.post(
    'glob:*/api/v1/report/*/execute',
    {
      execution_id: 'f47ac10b-58cc-4372-a567-0e02b2c3d479',
      message: 'Triggered',
    },
    { name: 'execute-report' },
  );

  renderAlertList();
  await screen.findByText('Weekly Sales Alert');

  // mockUser's subject is an editor of alert 1, so allowEdit is true,
  // meaning the trigger-now button is rendered.
  const triggerButtons = screen.getAllByTestId('trigger-now-action');
  expect(triggerButtons.length).toBeGreaterThanOrEqual(1);

  fireEvent.click(triggerButtons[0]);

  // Execute endpoint is called exactly once for the owned alert.
  await waitFor(() => {
    expect(fetchMock.callHistory.calls('execute-report')).toHaveLength(1);
  });
  expect(fetchMock.callHistory.calls('execute-report')[0].url).toMatch(
    /\/report\/\d+\/execute/,
  );
});

test('trigger-now action does not duplicate in-flight requests', async () => {
  // Slow down the response so we can fire two rapid clicks before it resolves.
  let resolveExecute: (value: unknown) => void;
  const pendingExecute = new Promise(resolve => {
    resolveExecute = resolve;
  });
  fetchMock.post(
    'glob:*/api/v1/report/*/execute',
    () =>
      pendingExecute.then(() => ({
        execution_id: 'f47ac10b-58cc-4372-a567-0e02b2c3d479',
        message: 'Triggered',
      })),
    { name: 'execute-report-slow' },
  );

  renderAlertList();
  await screen.findByText('Weekly Sales Alert');

  const triggerButtons = screen.getAllByTestId('trigger-now-action');
  fireEvent.click(triggerButtons[0]);
  fireEvent.click(triggerButtons[0]); // rapid double-click

  // Wait for the first (and only) request to be issued.
  await waitFor(() => {
    expect(fetchMock.callHistory.calls('execute-report-slow')).toHaveLength(1);
  });

  // Second click must not have triggered a second request.
  expect(fetchMock.callHistory.calls('execute-report-slow')).toHaveLength(1);

  // Resolve so the test cleanup is clean.
  resolveExecute!(undefined);
  await waitFor(() => {
    expect(fetchMock.callHistory.calls('execute-report-slow')).toHaveLength(1);
  });
});

test('trigger-now action displays correct success toast for Alert', async () => {
  const addSuccessToast = jest.fn();
  fetchMock.post(
    'glob:*/api/v1/report/*/execute',
    {
      execution_id: 'f47ac10b-58cc-4372-a567-0e02b2c3d479',
      message: 'Triggered',
    },
    { name: 'execute-alert-success' },
  );

  renderAlertList({ addSuccessToast });
  await screen.findByText('Weekly Sales Alert');

  const triggerButtons = screen.getAllByTestId('trigger-now-action');
  fireEvent.click(triggerButtons[0]);

  await waitFor(() => {
    expect(addSuccessToast).toHaveBeenCalledWith(
      'Alert "Weekly Sales Alert" triggered successfully [L10N]',
    );
  });
});

test('trigger-now action displays correct success toast for Report', async () => {
  const addSuccessToast = jest.fn();
  fetchMock.post(
    'glob:*/api/v1/report/*/execute',
    {
      execution_id: 'f47ac10b-58cc-4372-a567-0e02b2c3d479',
      message: 'Triggered',
    },
    { name: 'execute-report-success' },
  );

  renderAlertList({ isReportEnabled: true, addSuccessToast });
  await screen.findByText('Weekly Dashboard Report');

  const triggerButtons = screen.getAllByTestId('trigger-now-action');
  fireEvent.click(triggerButtons[0]);

  await waitFor(() => {
    expect(addSuccessToast).toHaveBeenCalledWith(
      'Report "Weekly Dashboard Report" triggered successfully [L10N]',
    );
  });
});

test('trigger-now action displays correct failure toast for Alert', async () => {
  const addDangerToast = jest.fn();
  fetchMock.post(
    'glob:*/api/v1/report/*/execute',
    {
      status: 500,
      body: { message: 'Database failure' },
    },
    { name: 'execute-alert-failure' },
  );

  renderAlertList({ addDangerToast });
  await screen.findByText('Weekly Sales Alert');

  const triggerButtons = screen.getAllByTestId('trigger-now-action');
  fireEvent.click(triggerButtons[0]);

  await waitFor(() => {
    expect(addDangerToast).toHaveBeenCalledWith(
      'Failed to trigger alert "Weekly Sales Alert": Database failure [L10N]',
    );
  });
});

test('trigger-now action displays correct failure toast for Report', async () => {
  const addDangerToast = jest.fn();
  fetchMock.post(
    'glob:*/api/v1/report/*/execute',
    {
      status: 500,
      body: { message: 'Renderer timeout' },
    },
    { name: 'execute-report-failure' },
  );

  renderAlertList({ isReportEnabled: true, addDangerToast });
  await screen.findByText('Weekly Dashboard Report');

  const triggerButtons = screen.getAllByTestId('trigger-now-action');
  fireEvent.click(triggerButtons[0]);

  await waitFor(() => {
    expect(addDangerToast).toHaveBeenCalledWith(
      'Failed to trigger report "Weekly Dashboard Report": Renderer timeout [L10N]',
    );
  });
});

test('configuration button is only shown to admins and opens the modal', async () => {
  fetchMock.get(
    'glob:*/api/v1/report/configuration/',
    {
      result: {
        alerts_attach_reports: true,
        alert_minimum_interval: 0,
        report_minimum_interval: 0,
        limit_recipients_to_users: false,
        allowed_email_domains: [],
      },
    },
    { name: 'configuration' },
  );

  const { unmount } = renderAlertList();
  await screen.findByText('Weekly Sales Alert');
  expect(
    screen.queryByTestId('report-configuration-button'),
  ).not.toBeInTheDocument();
  unmount();

  renderAlertList({
    user: {
      ...mockUser,
      username: 'admin',
      isActive: true,
      isAnonymous: false,
      roles: { Admin: [] },
      permissions: {},
    },
  });
  await screen.findByText('Weekly Sales Alert');
  fireEvent.click(screen.getByTestId('report-configuration-button'));

  expect(
    await screen.findByText('Alerts & Reports configuration'),
  ).toBeInTheDocument();
  await waitFor(() => {
    expect(fetchMock.callHistory.calls('configuration')).toHaveLength(1);
  });
});

test('every column fits at a 1440px viewport', async () => {
  const containerWidth = mockListViewContainerWidth(LAPTOP_CONTAINER_WIDTH);
  renderAlertList();
  await screen.findByText('Weekly Sales Alert');
  const table = screen.getByTestId('listview-table').querySelector('table')!;
  // The table does not scroll, so Actions is in view.
  expect(getColumnWidthTotal(table)).toBe(LAPTOP_CONTAINER_WIDTH);
  expect(getPinnedEndHeaders(table)).toEqual([]);
  containerWidth.mockRestore();
});

test('a refused Active toggle names the report and shows the reason', async () => {
  // The server explains what is wrong with this report; the generic handler
  // used to print the raw {"extra":[...]} payload and no report name.
  const addDangerToast = jest.fn();
  fetchMock.removeRoute('put-alert');
  fetchMock.put(
    ENDPOINTS.SINGLE,
    {
      status: 422,
      body: {
        message: {
          extra: [
            'The dashboard filter "State" this report uses no longer exists. ' +
              'Remove it from the report, or pick a filter the dashboard still has.',
          ],
        },
      },
    },
    { name: 'put-refused' },
  );

  renderAlertList({ isReportEnabled: true, addDangerToast });
  await screen.findByText('Weekly Dashboard Report');

  const switches = screen.getAllByRole('switch');
  fireEvent.click(switches[0]);

  await waitFor(() => {
    expect(addDangerToast).toHaveBeenCalledWith(
      'Could not update report "Weekly Dashboard Report". The dashboard filter ' +
        '"State" this report uses no longer exists. Remove it from the report, ' +
        'or pick a filter the dashboard still has.',
    );
  });
  const [[message]] = addDangerToast.mock.calls;
  expect(message).not.toContain('extra');
  expect(message).not.toContain('fetching');
});

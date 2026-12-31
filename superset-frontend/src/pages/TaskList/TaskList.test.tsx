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
import { MemoryRouter } from 'react-router-dom';
import fetchMock from 'fetch-mock';
import {
  render,
  screen,
  waitFor,
  fireEvent,
} from 'spec/helpers/testing-library';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import { TaskStatus, TaskScope } from 'src/features/tasks/types';
import TaskList from 'src/pages/TaskList';

// Set up window.featureFlags before importing TaskList
window.featureFlags = { GLOBAL_TASK_FRAMEWORK: true };

// Mock getBootstrapData before importing components that use it
jest.mock('src/utils/getBootstrapData', () => ({
  __esModule: true,
  default: () => ({
    user: {
      userId: 1,
      firstName: 'admin',
      lastName: 'user',
      roles: { Admin: [] },
    },
    common: {
      feature_flags: { GLOBAL_TASK_FRAMEWORK: true },
      conf: {},
    },
  }),
}));

const tasksInfoEndpoint = 'glob:*/api/v1/task/_info*';
const tasksCreatedByEndpoint = 'glob:*/api/v1/task/related/created_by*';
const tasksEndpoint = 'glob:*/api/v1/task/?*';
const taskCancelEndpoint = 'glob:*/api/v1/task/*/cancel';

const mockTasks = [
  {
    id: 1,
    uuid: 'task-uuid-1',
    task_key: 'test_task_1',
    task_type: 'data_export',
    task_name: 'Export Data Task',
    status: TaskStatus.Success,
    scope: TaskScope.Private,
    created_on: '2024-01-15T10:00:00Z',
    changed_on: '2024-01-15T10:05:00Z',
    created_on_delta_humanized: '5 minutes ago',
    started_at: '2024-01-15T10:00:01Z',
    ended_at: '2024-01-15T10:05:00Z',
    created_by: { id: 1, first_name: 'admin', last_name: 'user' },
    user_id: 1,
    payload: {},
    duration_seconds: 299,
    subscriber_count: 0,
    subscribers: [],
    properties: {
      is_abortable: null,
      progress_percent: 1.0,
      progress_current: null,
      progress_total: null,
      error_message: null,
      timeout: null,
      dedupe_count: 2,
    },
  },
  {
    id: 2,
    uuid: 'task-uuid-2',
    task_key: 'test_task_2',
    task_type: 'report_generation',
    task_name: null,
    status: TaskStatus.InProgress,
    scope: TaskScope.Private,
    created_on: '2024-01-15T11:00:00Z',
    changed_on: '2024-01-15T11:00:00Z',
    created_on_delta_humanized: '1 minute ago',
    started_at: '2024-01-15T11:00:01Z',
    ended_at: null,
    created_by: { id: 1, first_name: 'admin', last_name: 'user' },
    user_id: 1,
    payload: { report_id: 42 },
    duration_seconds: null,
    subscriber_count: 0,
    subscribers: [],
    properties: {
      is_abortable: true,
      progress_percent: 0.5,
      progress_current: null,
      progress_total: null,
      error_message: null,
      timeout: null,
    },
  },
  {
    id: 3,
    uuid: 'task-uuid-3',
    task_key: 'shared_task_1',
    task_type: 'bulk_operation',
    task_name: 'Shared Bulk Task',
    status: TaskStatus.Pending,
    scope: TaskScope.Shared,
    created_on: '2024-01-15T12:00:00Z',
    changed_on: '2024-01-15T12:00:00Z',
    created_on_delta_humanized: 'just now',
    started_at: null,
    ended_at: null,
    created_by: { id: 2, first_name: 'other', last_name: 'user' },
    user_id: 2,
    payload: {},
    duration_seconds: null,
    subscriber_count: 2,
    subscribers: [
      {
        user_id: 1,
        first_name: 'admin',
        last_name: 'user',
        subscribed_at: '2024-01-15T12:00:00Z',
      },
      {
        user_id: 2,
        first_name: 'other',
        last_name: 'user',
        subscribed_at: '2024-01-15T12:00:01Z',
      },
    ],
    depends_on: [
      {
        uuid: 'prereq-uuid-1',
        task_name: 'Totals Query',
        status: TaskStatus.InProgress,
      },
    ],
    properties: {
      is_abortable: null,
      progress_percent: null,
      progress_current: null,
      progress_total: null,
      error_message: null,
      timeout: null,
    },
  },
];

const mockUser = {
  userId: 1,
  firstName: 'admin',
  lastName: 'user',
};

fetchMock.get(
  tasksInfoEndpoint,
  { permissions: ['can_read', 'can_write'] },
  { name: tasksInfoEndpoint },
);
fetchMock.get(
  tasksCreatedByEndpoint,
  { result: [] },
  { name: tasksCreatedByEndpoint },
);
fetchMock.get(
  tasksEndpoint,
  { result: mockTasks, count: 3 },
  { name: tasksEndpoint },
);
fetchMock.post(
  taskCancelEndpoint,
  { action: 'aborted', message: 'Task cancelled' },
  { name: taskCancelEndpoint },
);

const renderTaskList = (props = {}, userProp = mockUser) =>
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <TaskList {...props} user={userProp} />
      </QueryParamProvider>
    </MemoryRouter>,
    { useRedux: true },
  );

beforeEach(() => {
  fetchMock.clearHistory();
});

test('renders TaskList with title, ListView, and fetches data from endpoints', async () => {
  renderTaskList();

  // Wait for data to load and verify title
  expect(await screen.findByText('Tasks')).toBeInTheDocument();
  expect(screen.getByTestId('task-list-view')).toBeInTheDocument();

  // Verify API calls were made
  expect(fetchMock.callHistory.calls(/task\/_info/).length).toBe(1);
  expect(fetchMock.callHistory.calls(/task\/\?q/).length).toBe(1);
});

test('displays task data including types, scope labels, and duration', async () => {
  renderTaskList();

  // Wait for data to load
  await screen.findByText('Export Data Task');

  // Task types
  expect(screen.getByText('data_export')).toBeInTheDocument();
  expect(screen.getByText('report_generation')).toBeInTheDocument();

  // Scope labels
  expect(screen.getAllByText('Private').length).toBeGreaterThan(0);
  expect(screen.getByText('Shared')).toBeInTheDocument();

  // Duration (299s = 4m 59s via prettyMs)
  expect(screen.getByText('4m 59s')).toBeInTheDocument();

  // Dependencies and dedupe counts render as icons in the Details column: the
  // partition icon for a task with prerequisites (depends_on) and the plus icon
  // + count for a reused task (dedupe_count). (antd PartitionOutlined/PlusOutlined
  // map to role "img" names "partition"/"plus".) The "waiting on N" state is
  // covered by TaskDependenciesPopover.test.tsx.
  expect(screen.getByRole('img', { name: 'partition' })).toBeInTheDocument();
  expect(screen.getByRole('img', { name: 'plus' })).toBeInTheDocument();
});

test('shows cancel button and modal for cancellable tasks', async () => {
  renderTaskList();

  // Wait for data to load
  await screen.findByText('test_task_2');

  // Cancel buttons exist for in-progress and shared tasks
  const stopIcons = screen.getAllByRole('img', { name: 'stop' });
  expect(stopIcons.length).toBeGreaterThan(0);

  // Click a cancel button to show confirmation modal
  const cancelButton = stopIcons.find(icon => icon.closest('button') !== null);
  expect(cancelButton).toBeDefined();
  fireEvent.click(cancelButton!);

  expect(await screen.findByText('Cancel Task')).toBeInTheDocument();
});

test('does not show cancel button for completed shared tasks', async () => {
  const completedSharedTask = {
    id: 4,
    uuid: 'task-uuid-4',
    task_key: 'completed_shared_task',
    task_type: 'bulk_operation',
    task_name: 'Completed Shared Task',
    status: TaskStatus.Success,
    scope: TaskScope.Shared,
    created_on: '2024-01-15T12:00:00Z',
    changed_on: '2024-01-15T12:05:00Z',
    created_on_delta_humanized: '5 minutes ago',
    started_at: '2024-01-15T12:00:01Z',
    ended_at: '2024-01-15T12:05:00Z',
    created_by: { id: 2, first_name: 'other', last_name: 'user' },
    user_id: 2,
    payload: {},
    duration_seconds: 299,
    subscriber_count: 1,
    subscribers: [
      {
        user_id: 1,
        first_name: 'admin',
        last_name: 'user',
        subscribed_at: '2024-01-15T12:00:00Z',
      },
    ],
    properties: {
      is_abortable: null,
      progress_percent: 1.0,
      progress_current: null,
      progress_total: null,
      error_message: null,
      timeout: null,
    },
  };

  fetchMock.modifyRoute(tasksEndpoint, {
    response: { result: [completedSharedTask], count: 1 },
  });

  renderTaskList();
  await screen.findByText('Completed Shared Task');

  // No action buttons with stop icons for completed tasks
  const stopIcons = screen.queryAllByRole('img', { name: 'stop' });
  const actionButtons = stopIcons.filter(
    icon => icon.closest('button') !== null,
  );
  expect(actionButtons).toHaveLength(0);

  // Restore mock
  fetchMock.modifyRoute(tasksEndpoint, {
    response: { result: mockTasks, count: 3 },
  });
});

test('displays empty state when no tasks', async () => {
  fetchMock.modifyRoute(tasksEndpoint, {
    response: { result: [], count: 0 },
  });

  renderTaskList();

  await waitFor(() => {
    expect(screen.getByText('No tasks yet')).toBeInTheDocument();
  });

  // Restore mock
  fetchMock.modifyRoute(tasksEndpoint, {
    response: { result: mockTasks, count: 3 },
  });
});

test('shows the full task name once, truncated only by its cell', async () => {
  const longName = 'Export every dashboard and chart for the quarterly review';
  fetchMock.removeRoute(tasksEndpoint);
  fetchMock.get(
    tasksEndpoint,
    { result: [{ ...mockTasks[0], task_name: longName }], count: 1 },
    { name: tasksEndpoint },
  );
  try {
    renderTaskList();

    // No JS cut: the cell's CSS ellipsis is the only truncation.
    expect(await screen.findByText(longName)).toBeInTheDocument();
    expect(screen.queryByText(/\.\.\.$/)).not.toBeInTheDocument();
  } finally {
    fetchMock.removeRoute(tasksEndpoint);
    fetchMock.get(
      tasksEndpoint,
      { result: mockTasks, count: 3 },
      { name: tasksEndpoint },
    );
  }
});

test('shows a notice and requests no tasks when the feature flag is off', async () => {
  window.featureFlags = { GLOBAL_TASK_FRAMEWORK: false };
  try {
    renderTaskList();

    expect(await screen.findByText('Feature Not Enabled')).toBeInTheDocument();
    expect(screen.getByText('Tasks')).toBeInTheDocument();
    expect(screen.queryByTestId('task-list-view')).not.toBeInTheDocument();
    expect(fetchMock.callHistory.calls(/api\/v1\/task\//).length).toBe(0);
  } finally {
    window.featureFlags = { GLOBAL_TASK_FRAMEWORK: true };
  }
});

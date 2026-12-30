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
import { mockUserSubjectsBootstrapData } from 'spec/helpers/mockBootstrapData';
import {
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import { FeatureFlag, SupersetClient } from '@superset-ui/core';
import { createMemoryHistory } from 'history';
import { Router } from 'react-router-dom';
import { configureStore } from '@reduxjs/toolkit';
import fetchMock from 'fetch-mock';
import * as hooks from 'src/views/CRUD/hooks';
import handleResourceExport from 'src/utils/export';
import DashboardTable from './DashboardTable';

jest.mock('src/utils/export', () => ({
  __esModule: true,
  default: jest.fn(),
}));

jest.mock('src/utils/getBootstrapData', () =>
  mockUserSubjectsBootstrapData([1]),
);

const mockExport = handleResourceExport as jest.MockedFunction<
  typeof handleResourceExport
>;

jest.mock('src/views/CRUD/utils', () => ({
  ...jest.requireActual('src/views/CRUD/utils'),
  handleDashboardDelete: jest
    .fn()
    .mockImplementation((dashboard, refreshData) => {
      refreshData();
      return Promise.resolve();
    }),
}));

jest.mock('src/views/CRUD/hooks', () => ({
  ...jest.requireActual('src/views/CRUD/hooks'),
  useListViewResource: jest.fn().mockReturnValue({
    state: {
      loading: false,
      resourceCollection: [],
      resourceCount: 0,
      bulkSelectEnabled: false,
      lastFetched: undefined,
    },
    setResourceCollection: jest.fn(),
    hasPerm: jest.fn().mockReturnValue(true),
    refreshData: jest.fn(),
    fetchData: jest.fn(),
    toggleBulkSelect: jest.fn(),
  }),
  useFavoriteStatus: jest.fn().mockReturnValue([jest.fn(), {}]),
}));

const mockDashboards = [
  {
    id: 1,
    dashboard_title: 'Test Dashboard 1',
    changed_on_delta_humanized: '1 day ago',
    url: '/dashboard/1',
    thumbnail_url: '/thumbnail/1',
    editors: [{ id: 1, label: 'Test User', type: 1 }],
  },
  {
    id: 2,
    dashboard_title: 'Test Dashboard 2',
    changed_on_delta_humanized: '2 days ago',
    url: '/dashboard/2',
    thumbnail_url: '/thumbnail/2',
    editors: [{ id: 1, label: 'Test User', type: 1 }],
  },
];

const mockUser = {
  userId: 1,
  firstName: 'Test',
  lastName: 'User',
};

const userWithPermissions = (permissions: [string, string][]) => ({
  ...mockUser,
  roles: { TestRole: permissions },
});

const defaultProps = {
  user: mockUser,
  addDangerToast: jest.fn(),
  addSuccessToast: jest.fn(),
  mine: [],
  showThumbnails: true,
  otherTabData: [],
  otherTabFilters: [],
  otherTabTitle: 'Examples',
};

const history = createMemoryHistory();
const store = configureStore({
  reducer: {
    dashboards: (state = { dashboards: [] }) => state,
  },
  preloadedState: {
    dashboards: {
      dashboards: mockDashboards,
    },
  },
});

beforeEach(() => {
  jest.spyOn(SupersetClient, 'get').mockImplementation(() =>
    Promise.resolve({
      json: {
        result: mockDashboards[0],
      },
      response: new Response(),
    }),
  );

  const getDashboardMockUrl = 'glob:*/api/v1/dashboard/*';
  fetchMock.removeRoute(getDashboardMockUrl);
  fetchMock.get(
    getDashboardMockUrl,
    {
      result: mockDashboards[0],
    },
    { name: getDashboardMockUrl },
  );

  // Mock loading state for first render
  jest.spyOn(hooks, 'useListViewResource').mockImplementationOnce(() => ({
    state: {
      loading: true,
      resourceCollection: [],
      resourceCount: 0,
      bulkSelectEnabled: false,
      lastFetched: undefined,
    },
    setResourceCollection: jest.fn(),
    hasPerm: jest.fn().mockReturnValue(true),
    refreshData: jest.fn(),
    fetchData: jest.fn(),
    toggleBulkSelect: jest.fn(),
  }));
});

test('renders loading state initially', () => {
  render(
    <Router history={history}>
      <DashboardTable {...defaultProps} />
    </Router>,
    { store },
  );
  expect(screen.getByRole('img', { name: 'empty' })).toBeInTheDocument();
});

test('renders empty state when no dashboards', async () => {
  render(
    <Router history={history}>
      <DashboardTable {...defaultProps} />
    </Router>,
    { store },
  );

  await waitFor(() => {
    expect(screen.getByText('No results')).toBeInTheDocument();
  });
});

test('renders dashboard cards when data is loaded', async () => {
  jest.spyOn(hooks, 'useListViewResource').mockImplementation(() => ({
    state: {
      loading: false,
      resourceCollection: mockDashboards,
      resourceCount: mockDashboards.length,
      bulkSelectEnabled: false,
      lastFetched: new Date().toISOString(),
    },
    setResourceCollection: jest.fn(),
    hasPerm: jest.fn().mockReturnValue(true),
    refreshData: jest.fn(),
    fetchData: jest.fn(),
    toggleBulkSelect: jest.fn(),
  }));

  render(
    <Router history={history}>
      <DashboardTable {...defaultProps} mine={mockDashboards} />
    </Router>,
    { store },
  );

  await waitFor(() => {
    mockDashboards.forEach(dashboard => {
      expect(screen.getByText(dashboard.dashboard_title)).toBeInTheDocument();
    });
  });
});

test('switches to Mine tab correctly', async () => {
  const props = {
    ...defaultProps,
    mine: mockDashboards,
  };

  render(
    <Router history={history}>
      <DashboardTable {...props} />
    </Router>,
    { store },
  );

  const mineTab = screen.getByRole('menuitem', { name: /mine/i });
  await userEvent.click(mineTab);
  await waitFor(() => {
    expect(mineTab).toHaveClass('ant-menu-item-selected');
  });
});

test('handles create dashboard button click', async () => {
  const assignMock = jest.fn();
  const locationSpy = jest.spyOn(window, 'location', 'get').mockReturnValue({
    ...window.location,
    assign: assignMock,
  } as Location);

  render(
    <Router history={history}>
      <DashboardTable
        {...defaultProps}
        user={userWithPermissions([['can_write', 'Dashboard']])}
      />
    </Router>,
    { store },
  );

  const createButton = screen.getByRole('button', { name: /dashboard$/i });
  // No pending state before the click — the button is idle.
  expect(createButton).not.toHaveClass('ant-btn-loading');
  await userEvent.click(createButton);
  expect(assignMock).toHaveBeenCalledWith('/dashboard/new/');
  // /dashboard/new/ is a hard navigation whose GET creates the dashboard
  // server-side; the button must show a loading state for the whole
  // round-trip instead of looking dead (issue #43385).
  await waitFor(() => {
    expect(createButton).toHaveClass('ant-btn-loading');
  });
  locationSpy.mockRestore();
});

test('switches to Other tab when available', async () => {
  const props = {
    ...defaultProps,
    otherTabData: mockDashboards,
    otherTabTitle: 'Examples',
  };

  render(
    <Router history={history}>
      <DashboardTable {...props} />
    </Router>,
    { store },
  );

  const otherTab = screen.getByRole('tab', { name: 'Examples' });
  await userEvent.click(otherTab);
  expect(otherTab).toHaveClass('active');
});

test('handles bulk dashboard export with correct ID and shows spinner', async () => {
  // Mock export to take some time before calling the done callback
  mockExport.mockImplementation(
    (resource: string, ids: number[], done: () => void) =>
      new Promise(resolve => {
        setTimeout(() => {
          done();
          resolve();
        }, 100);
      }),
  );

  const props = {
    ...defaultProps,
    mine: mockDashboards,
  };

  jest.spyOn(hooks, 'useListViewResource').mockImplementation(() => ({
    state: {
      loading: false,
      resourceCollection: mockDashboards,
      resourceCount: mockDashboards.length,
      bulkSelectEnabled: false,
      lastFetched: new Date().toISOString(),
    },
    setResourceCollection: jest.fn(),
    hasPerm: jest.fn().mockReturnValue(true),
    refreshData: jest.fn(),
    fetchData: jest.fn(),
    toggleBulkSelect: jest.fn(),
  }));

  render(
    <Router history={history}>
      <DashboardTable {...props} />
    </Router>,
    { store },
  );

  const [moreOptionsButton] = screen.getAllByRole('img', {
    name: 'more',
  });
  await userEvent.click(moreOptionsButton);

  // Wait for dropdown menu to appear
  await waitFor(() => {
    expect(screen.getByText('Export')).toBeInTheDocument();
  });

  const exportOption = screen.getByText('Export');
  await userEvent.click(exportOption);

  // Verify spinner shows up during export
  await waitFor(() => {
    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  // Verify the export was called with correct parameters
  expect(mockExport).toHaveBeenCalledWith(
    'dashboard',
    [1],
    expect.any(Function),
  );

  // Wait for export to complete and spinner to disappear
  await waitFor(
    () => {
      expect(screen.queryByRole('status')).not.toBeInTheDocument();
    },
    { timeout: 3000 },
  );
});

test('handles dashboard deletion confirmation', async () => {
  const onActivityRefresh = jest.fn();
  const props = {
    ...defaultProps,
    mine: mockDashboards,
    onActivityRefresh,
  };

  const refreshDataMock = jest.fn();
  jest.spyOn(hooks, 'useListViewResource').mockImplementation(() => ({
    state: {
      loading: false,
      resourceCollection: mockDashboards,
      resourceCount: mockDashboards.length,
      bulkSelectEnabled: false,
      lastFetched: new Date().toISOString(),
    },
    setResourceCollection: jest.fn(),
    hasPerm: jest.fn().mockReturnValue(true),
    refreshData: refreshDataMock,
    fetchData: jest.fn(),
    toggleBulkSelect: jest.fn(),
  }));

  // Defer the delete so the test can observe the state before it resolves.
  let resolveDelete: () => void = () => {};
  const mockHandleDashboardDelete =
    require('src/views/CRUD/utils').handleDashboardDelete;
  mockHandleDashboardDelete.mockImplementationOnce(
    (_dashboard: unknown, refreshData: () => void) =>
      new Promise<void>(resolve => {
        resolveDelete = () => {
          refreshData();
          resolve();
        };
      }),
  );

  render(
    <Router history={history}>
      <DashboardTable {...props} />
    </Router>,
    { store },
  );

  const [moreOptionsButton] = screen.getAllByLabelText('more');
  await userEvent.click(moreOptionsButton);

  await waitFor(() => {
    expect(screen.getByText('Delete')).toBeInTheDocument();
  });

  const deleteOption = screen.getByText('Delete');
  await userEvent.click(deleteOption);

  const confirmDeleteButton = screen.getByTestId('modal-confirm-button');
  expect(confirmDeleteButton).toBeDisabled();

  // Type DELETE in the confirmation input
  const deleteInput = screen.getByTestId('delete-modal-input');
  await userEvent.type(deleteInput, 'DELETE');

  await waitFor(() => {
    expect(confirmDeleteButton).toBeEnabled();
  });

  // Click the now-enabled Delete button
  await userEvent.click(confirmDeleteButton);

  await waitFor(() => {
    expect(mockHandleDashboardDelete).toHaveBeenCalled();
  });
  // The delete has not succeeded yet, so nothing may refresh.
  expect(refreshDataMock).not.toHaveBeenCalled();
  expect(onActivityRefresh).not.toHaveBeenCalled();

  resolveDelete();

  await waitFor(
    () => {
      expect(refreshDataMock).toHaveBeenCalled();
    },
    { timeout: 3000 },
  );

  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(onActivityRefresh).toHaveBeenCalledTimes(1);
});

test('passes correct parameters to handleDashboardDelete for Other tab', async () => {
  const mockHandleDashboardDelete =
    require('src/views/CRUD/utils').handleDashboardDelete;
  mockHandleDashboardDelete.mockClear();

  const refreshDataMock = jest.fn();
  const fetchDataMock = jest.fn().mockName('getData');

  jest.spyOn(hooks, 'useListViewResource').mockImplementation(() => ({
    state: {
      loading: false,
      resourceCollection: mockDashboards,
      resourceCount: mockDashboards.length,
      bulkSelectEnabled: false,
      lastFetched: new Date().toISOString(),
    },
    setResourceCollection: jest.fn(),
    hasPerm: jest.fn().mockReturnValue(true),
    refreshData: refreshDataMock,
    fetchData: fetchDataMock,
    toggleBulkSelect: jest.fn(),
  }));

  const onActivityRefresh = jest.fn();
  const props = {
    ...defaultProps,
    otherTabData: mockDashboards,
    otherTabTitle: 'All',
    onActivityRefresh,
  };

  render(
    <Router history={history}>
      <DashboardTable {...props} />
    </Router>,
    { store },
  );

  await waitFor(() => {
    expect(screen.getByText('Test Dashboard 1')).toBeInTheDocument();
  });

  const otherTab = screen.getByRole('tab', { name: 'All' });
  await userEvent.click(otherTab);

  await waitFor(() => {
    expect(screen.getByText('Test Dashboard 1')).toBeInTheDocument();
  });

  const moreOptionsButtons = screen.getAllByLabelText(/more|options/i);
  expect(moreOptionsButtons.length).toBeGreaterThan(0);

  await userEvent.click(moreOptionsButtons[0]);

  await waitFor(() => {
    expect(screen.getByText('Delete')).toBeInTheDocument();
  });

  const deleteOption = screen.getByText('Delete');
  await userEvent.click(deleteOption);

  await waitFor(() => {
    expect(screen.getByText('Please confirm')).toBeInTheDocument();
    expect(screen.getByTestId('delete-modal-input')).toBeInTheDocument();
  });

  const deleteInput = screen.getByTestId('delete-modal-input');
  await userEvent.type(deleteInput, 'DELETE');

  const confirmDeleteButton = screen.getByTestId('modal-confirm-button');

  await waitFor(() => {
    expect(confirmDeleteButton).toBeEnabled();
  });

  await userEvent.click(confirmDeleteButton);

  await waitFor(() => {
    expect(mockHandleDashboardDelete).toHaveBeenCalled();
  });

  expect(mockHandleDashboardDelete).toHaveBeenCalledWith(
    expect.objectContaining({
      id: 1,
      dashboard_title: 'Test Dashboard 1',
    }),
    expect.any(Function),
    expect.any(Function),
    expect.any(Function),
    'Other',
    mockUser.userId,
    expect.any(Function),
  );

  const [lastCall] = mockHandleDashboardDelete.mock.calls;
  const [, , , , , , getDataParam] = lastCall;

  // The default mock also invokes refreshData; isolate the getData path.
  onActivityRefresh.mockClear();
  getDataParam('Other');
  expect(fetchDataMock).toHaveBeenCalledWith({
    filters: [],
    pageIndex: 0,
    pageSize: 5,
    sortBy: [{ desc: true, id: 'changed_on_delta_humanized' }],
  });
  expect(onActivityRefresh).toHaveBeenCalledTimes(1);
});

test('with soft delete on, the card delete flow shows the archive dialog', async () => {
  const originalFlags = window.featureFlags;
  window.featureFlags = { [FeatureFlag.SoftDelete]: true };
  try {
    const refreshDataMock = jest.fn();
    jest.spyOn(hooks, 'useListViewResource').mockImplementation(() => ({
      state: {
        loading: false,
        resourceCollection: mockDashboards,
        resourceCount: mockDashboards.length,
        bulkSelectEnabled: false,
        lastFetched: new Date().toISOString(),
      },
      setResourceCollection: jest.fn(),
      hasPerm: jest.fn().mockReturnValue(true),
      refreshData: refreshDataMock,
      fetchData: jest.fn(),
      toggleBulkSelect: jest.fn(),
    }));

    render(
      <Router history={history}>
        <DashboardTable {...defaultProps} mine={mockDashboards} />
      </Router>,
      { store },
    );

    await userEvent.click(screen.getAllByLabelText('more')[0]);
    await userEvent.click(await screen.findByText('Archive'));

    const dialog = await screen.findByRole('dialog');
    expect(
      within(dialog).getByText(mockDashboards[0].dashboard_title, {
        selector: 'bdi',
      }),
    ).toBeInTheDocument();
    // The body comes from the shared soft-delete copy module; pin its stable
    // prefix rather than the retention-dependent full sentence.
    expect(
      within(dialog).getByText(
        /This dashboard will be moved to Recently Archived/,
      ),
    ).toBeInTheDocument();
    // Recoverable deletes drop the type-DELETE friction.
    expect(
      within(dialog).queryByTestId('delete-modal-input'),
    ).not.toBeInTheDocument();

    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Archive' }),
    );
    await waitFor(() => expect(refreshDataMock).toHaveBeenCalled());
  } finally {
    window.featureFlags = originalFlags;
  }
});

test('notifies the Home activity feed through both delete refresh paths', async () => {
  const mockHandleDashboardDelete =
    require('src/views/CRUD/utils').handleDashboardDelete;
  mockHandleDashboardDelete.mockClear();
  const onActivityRefresh = jest.fn();

  jest.spyOn(hooks, 'useListViewResource').mockImplementation(() => ({
    state: {
      loading: false,
      resourceCollection: mockDashboards,
      resourceCount: mockDashboards.length,
      bulkSelectEnabled: false,
      lastFetched: new Date().toISOString(),
    },
    setResourceCollection: jest.fn(),
    hasPerm: jest.fn().mockReturnValue(true),
    refreshData: jest.fn(),
    fetchData: jest.fn(),
    toggleBulkSelect: jest.fn(),
  }));

  render(
    <Router history={history}>
      <DashboardTable
        {...defaultProps}
        mine={mockDashboards}
        onActivityRefresh={onActivityRefresh}
      />
    </Router>,
    { store },
  );

  await userEvent.click(screen.getAllByLabelText('more')[0]);
  await userEvent.click(await screen.findByText('Delete'));
  expect(onActivityRefresh).not.toHaveBeenCalled();
  // Set the confirmation text in one change event: typing it key by key can
  // race the modal's autofocus and drop characters.
  fireEvent.change(screen.getByTestId('delete-modal-input'), {
    target: { value: 'DELETE' },
  });
  const confirmButton = screen.getByTestId('modal-confirm-button');
  await waitFor(() => expect(confirmButton).toBeEnabled());
  await userEvent.click(confirmButton);

  // The mocked handleDashboardDelete invokes the refreshData callback, which
  // stands in for a successful delete on the Mine/Favorite tabs.
  await waitFor(() => {
    expect(onActivityRefresh).toHaveBeenCalledTimes(1);
  });

  // The Other tab refreshes through the getData callback instead.
  const [[, , , , , , getDataParam]] = mockHandleDashboardDelete.mock.calls;
  getDataParam('Other');
  expect(onActivityRefresh).toHaveBeenCalledTimes(2);
});

const renderEmptyTableAs = (permissions: [string, string][]) => {
  // Replaces the one-off loading state queued by beforeEach.
  jest
    .spyOn(hooks, 'useListViewResource')
    .mockReset()
    .mockReturnValue({
      state: {
        loading: false,
        resourceCollection: [],
        resourceCount: 0,
        bulkSelectEnabled: false,
        lastFetched: undefined,
      },
      setResourceCollection: jest.fn(),
      hasPerm: jest.fn().mockReturnValue(true),
      refreshData: jest.fn(),
      fetchData: jest.fn(),
      toggleBulkSelect: jest.fn(),
    });
  window.localStorage.clear();

  render(
    <Router history={history}>
      <DashboardTable
        {...defaultProps}
        user={userWithPermissions(permissions)}
      />
    </Router>,
    { store },
  );
};

test('offers the create actions to a user who can write dashboards', () => {
  renderEmptyTableAs([['can_write', 'Dashboard']]);

  // One in the section header, one in the empty state.
  expect(screen.getAllByRole('button', { name: /dashboard$/i })).toHaveLength(
    2,
  );
  expect(screen.getByText('View All »')).toBeInTheDocument();
});

test('hides the create actions from a user who cannot write dashboards', () => {
  renderEmptyTableAs([
    ['can_read', 'Dashboard'],
    ['can_write', 'Chart'],
  ]);

  expect(screen.getByText('Nothing here yet')).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: /dashboard$/i }),
  ).not.toBeInTheDocument();
  expect(screen.getByText('View All »')).toBeInTheDocument();
});

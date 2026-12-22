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

import { createMemoryHistory, type Update } from 'history';
import { MemoryRouter, Router } from 'react-router-dom';
import userEvent from '@testing-library/user-event';
import { isFeatureEnabled } from '@superset-ui/core';

import {
  act,
  render,
  screen,
  fireEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import { SubjectType } from 'src/types/Subject';
import type { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';

import DashboardCard from './DashboardCard';

const aliceEditor = { id: 1, label: 'Alice Doe', type: SubjectType.User };
const bobEditor = { id: 2, label: 'Bob Smith', type: SubjectType.User };

const mockDashboard = {
  id: 1,
  dashboard_title: 'Sample Dashboard',
  certified_by: 'John Doe',
  certification_details: 'Certified on 2022-01-01',
  published: true,
  url: '/dashboard/1',
  changed_on_utc: '2024-01-01T00:00:00',
  changed_on_delta_humanized: '2 days ago',
  changed_by_name: 'John Doe',
  changed_by: 'john.doe@example.com',
  editors: [aliceEditor, bobEditor],
};

const mockHasPerm = jest.fn().mockReturnValue(true);
const mockOpenDashboardEditModal = jest.fn();
const mockSaveFavoriteStatus = jest.fn();
const mockHandleBulkDashboardExport = jest.fn();
const mockOnDelete = jest.fn();
const nonEditorUser: UserWithPermissionsAndRoles = {
  userId: 9,
  firstName: 'Other',
  lastName: 'User',
  username: 'other',
  isActive: true,
  isAnonymous: false,
  permissions: {},
  roles: { Alpha: [] },
  groups: [],
};

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const mockedIsFeatureEnabled = isFeatureEnabled as jest.Mock;

beforeEach(() => {
  mockedIsFeatureEnabled.mockReturnValue(true);
});

afterAll(() => {
  mockedIsFeatureEnabled.mockClear();
});

afterEach(() => {
  jest.restoreAllMocks();
});

beforeEach(() => {
  render(
    <MemoryRouter>
      <DashboardCard
        dashboard={mockDashboard}
        hasPerm={mockHasPerm}
        bulkSelectEnabled={false}
        loading={false}
        openDashboardEditModal={mockOpenDashboardEditModal}
        saveFavoriteStatus={mockSaveFavoriteStatus}
        favoriteStatus={false}
        handleBulkDashboardExport={mockHandleBulkDashboardExport}
        onDelete={mockOnDelete}
      />
    </MemoryRouter>,
  );
});

test('Renders the dashboard title', () => {
  const titleElement = screen.getByText('Sample Dashboard');
  expect(titleElement).toBeInTheDocument();
});

test('shows the download icon in the dashboard export menu item', async () => {
  fireEvent.click(screen.getByTestId('dashboard-card-menu'));
  const exportButton = await screen.findByTestId(
    'dashboard-card-option-export-button',
  );
  expect(within(exportButton).getByTestId('download')).toBeInTheDocument();
});

test.each([true, false])(
  'keyboard reaches permission hints before opening the menu (soft delete=%s)',
  async enabled => {
    mockedIsFeatureEnabled.mockReturnValue(enabled);
    const { container } = render(
      <MemoryRouter>
        <DashboardCard
          dashboard={mockDashboard}
          hasPerm={mockHasPerm}
          bulkSelectEnabled={false}
          loading={false}
          favoriteStatus={false}
          saveFavoriteStatus={mockSaveFavoriteStatus}
          handleBulkDashboardExport={mockHandleBulkDashboardExport}
          onDelete={mockOnDelete}
          openDashboardEditModal={mockOpenDashboardEditModal}
          user={nonEditorUser}
        />
      </MemoryRouter>,
    );
    const menuButton = within(container).getByTestId('dashboard-card-menu');
    // Native Tab keyCode matters: rc-dropdown consumes keyCode 9 while open.
    for (let i = 0; i < 20 && document.activeElement !== menuButton; i += 1) {
      fireEvent.keyDown(document.activeElement!, {
        key: 'Tab',
        code: 'Tab',
        keyCode: 9,
        which: 9,
      });
      await userEvent.tab();
      fireEvent.keyUp(document.activeElement!, {
        key: 'Tab',
        code: 'Tab',
        keyCode: 9,
        which: 9,
      });
    }
    expect(menuButton).toHaveFocus();
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    const tooltip = await screen.findByRole('tooltip');
    expect(tooltip).toHaveTextContent('in order to edit.');
    expect(tooltip).toHaveTextContent(
      `in order to ${enabled ? 'archive' : 'delete'}.`,
    );
  },
);

test.each([
  [true, 'archive'],
  [false, 'delete'],
])(
  'soft delete %s uses the dashboard card permission hint for %s',
  async (enabled, verb) => {
    mockedIsFeatureEnabled.mockReturnValue(enabled);
    const { container } = render(
      <MemoryRouter>
        <DashboardCard
          dashboard={mockDashboard}
          hasPerm={mockHasPerm}
          bulkSelectEnabled={false}
          loading={false}
          saveFavoriteStatus={mockSaveFavoriteStatus}
          favoriteStatus={false}
          handleBulkDashboardExport={mockHandleBulkDashboardExport}
          onDelete={mockOnDelete}
          openDashboardEditModal={mockOpenDashboardEditModal}
          user={nonEditorUser}
        />
      </MemoryRouter>,
    );
    fireEvent.click(within(container).getByTestId('dashboard-card-menu'));
    await userEvent.hover(
      screen.getByTestId('dashboard-card-option-delete-button'),
    );
    const archiveButton = screen.getByTestId(
      'dashboard-card-option-delete-button',
    );
    expect(archiveButton).toBeDisabled();
    const editButton = screen.getByTestId('dashboard-card-option-edit-button');
    expect(editButton).toBeDisabled();
    expect(editButton.parentElement).not.toHaveAttribute('tabindex');
    expect(archiveButton.parentElement).not.toHaveAttribute('tabindex');

    expect(editButton).toHaveStyleRule('cursor', 'not-allowed', {
      target: ':disabled',
    });
    expect(archiveButton).toHaveAttribute('aria-disabled', 'true');
    expect(archiveButton).toHaveStyleRule('color', 'inherit');
    expect(archiveButton).toHaveStyleRule('cursor', 'not-allowed', {
      target: ':disabled',
    });
    fireEvent.click(archiveButton);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      `You must be a dashboard editor in order to ${verb}.`,
    );
  },
);

test('Renders the certification details', () => {
  const certificationDetailsElement = screen.getByLabelText(/certified/i);
  expect(certificationDetailsElement).toBeInTheDocument();
});

test('Renders the published status', () => {
  const publishedElement = screen.getByText(/published/i);
  expect(publishedElement).toBeInTheDocument();
});

test('Renders the modified date', () => {
  const modifiedDateElement = screen.getByText('Modified 2 days ago');
  expect(modifiedDateElement).toBeInTheDocument();
});

test('clicking the thumbnail navigates to the dashboard exactly once', () => {
  // The cover is a router link and the whole card is clickable, so a click on
  // the cover used to be handled twice and pushed two identical entries, which
  // left the Back button popping the duplicate rather than returning the user
  // to the page they came from.
  jest.spyOn(global, 'fetch').mockResolvedValue({
    blob: () => Promise.resolve(new Blob([''], { type: 'image/png' })),
  } as Response);
  const history = createMemoryHistory({
    initialEntries: ['/superset/welcome/'],
  });
  const { container } = render(
    <Router history={history}>
      <DashboardCard
        dashboard={mockDashboard}
        hasPerm={mockHasPerm}
        bulkSelectEnabled={false}
        loading={false}
        showThumbnails
        openDashboardEditModal={mockOpenDashboardEditModal}
        saveFavoriteStatus={mockSaveFavoriteStatus}
        favoriteStatus={false}
        handleBulkDashboardExport={mockHandleBulkDashboardExport}
        onDelete={mockOnDelete}
      />
    </Router>,
  );
  const navigations: string[] = [];
  history.listen(({ action, location }: Update) =>
    navigations.push(`${action} ${location.pathname}`),
  );

  fireEvent.click(within(container).getByRole('link'));

  expect(navigations).toEqual(['PUSH /dashboard/1']);
});

let fetchSpy: jest.SpyInstance;

function spyOnThumbnailFetch() {
  fetchSpy = jest.spyOn(global, 'fetch').mockResolvedValue({
    blob: () => Promise.resolve(new Blob([''], { type: 'image/png' })),
  } as Response);
  return () => {
    fetchSpy.mockRestore();
  };
}

const renderCard = (dashboard: object) =>
  render(
    <MemoryRouter>
      <DashboardCard
        dashboard={dashboard as any}
        hasPerm={() => true}
        bulkSelectEnabled={false}
        loading={false}
        showThumbnails
        saveFavoriteStatus={() => {}}
        favoriteStatus={false}
        handleBulkDashboardExport={() => {}}
        onDelete={() => {}}
      />
    </MemoryRouter>,
  );

test('constructs thumbnail URL from dashboard id and changed_on_utc', async () => {
  const restoreFetch = spyOnThumbnailFetch();
  try {
    renderCard({
      id: 2,
      changed_by_name: '',
      changed_by: '',
      dashboard_title: 'UTC Dashboard',
      published: false,
      url: '/dashboard/2',
      editors: [aliceEditor, bobEditor],
      changed_on_utc: '2024-01-01T00:00:00',
    });

    await waitFor(() =>
      expect(fetchSpy).toHaveBeenCalledWith(
        expect.stringMatching(
          /\/api\/v1\/dashboard\/2\/thumbnail\/2024-01-01T00%3A00%3A00\/$/,
        ),
        expect.objectContaining({ method: 'GET' }),
      ),
    );
  } finally {
    restoreFetch();
  }
});

test('falls back to changed_on when changed_on_utc is absent', async () => {
  const restoreFetch = spyOnThumbnailFetch();
  try {
    renderCard({
      id: 3,
      changed_by_name: '',
      changed_by: '',
      dashboard_title: 'Fallback Dashboard',
      published: false,
      url: '/dashboard/3',
      editors: [aliceEditor, bobEditor],
      changed_on: '2024-06-01T12:00:00',
    });

    await waitFor(() =>
      expect(fetchSpy).toHaveBeenCalledWith(
        expect.stringMatching(
          /\/api\/v1\/dashboard\/3\/thumbnail\/2024-06-01T12%3A00%3A00\/$/,
        ),
        expect.objectContaining({ method: 'GET' }),
      ),
    );
  } finally {
    restoreFetch();
  }
});

test('renders no thumbnail when both changed_on_utc and changed_on are absent', async () => {
  const restoreFetch = spyOnThumbnailFetch();
  try {
    renderCard({
      id: 4,
      changed_by_name: '',
      changed_by: '',
      dashboard_title: 'No Timestamp Dashboard',
      published: false,
      url: '/dashboard/4',
      editors: [aliceEditor, bobEditor],
    });

    // The thumbnail request starts asynchronously (after auth), so drain
    // pending effects and promises before asserting nothing was fetched.
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 0));
    });

    expect(fetchSpy).not.toHaveBeenCalled();
  } finally {
    restoreFetch();
  }
});

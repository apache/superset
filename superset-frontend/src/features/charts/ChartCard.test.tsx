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
import { Router } from 'react-router-dom';
import userEvent from '@testing-library/user-event';
import { isFeatureEnabled, FeatureFlag } from '@superset-ui/core';
import {
  render,
  screen,
  fireEvent,
  within,
} from 'spec/helpers/testing-library';
import type Chart from 'src/types/Chart';
import type { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import ChartCard from './ChartCard';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const mockChart = {
  id: 1,
  slice_name: 'Sample Chart',
  url: '/explore/?slice_id=1',
  changed_on_delta_humanized: '2 days ago',
  datasource_name_text: 'Sample dataset',
  thumbnail_url: '/thumbnail.png',
} as Chart;

// Admin qualifies as editor, so the card's delete entry is enabled.
const adminUser = {
  userId: 1,
  username: 'admin',
  roles: { Admin: [] },
  permissions: {},
} as unknown as UserWithPermissionsAndRoles;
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

const renderCard = (
  history: ReturnType<typeof createMemoryHistory>,
  props: Partial<React.ComponentProps<typeof ChartCard>> = {},
) =>
  render(
    <Router history={history}>
      <ChartCard
        chart={mockChart}
        hasPerm={() => true}
        openChartEditModal={jest.fn()}
        bulkSelectEnabled={false}
        addDangerToast={jest.fn()}
        addSuccessToast={jest.fn()}
        refreshData={jest.fn()}
        saveFavoriteStatus={jest.fn()}
        favoriteStatus={false}
        showThumbnails
        handleBulkChartExport={jest.fn()}
        {...props}
      />
    </Router>,
  );

const recordNavigations = (
  history: ReturnType<typeof createMemoryHistory>,
): string[] => {
  const navigations: string[] = [];
  history.listen(({ action, location }: Update) =>
    navigations.push(`${action} ${location.pathname}${location.search}`),
  );
  return navigations;
};

beforeEach(() => {
  (isFeatureEnabled as jest.Mock).mockReturnValue(true);
});

afterEach(() => {
  (isFeatureEnabled as jest.Mock).mockReset();
});

test('renders the chart title', () => {
  renderCard(createMemoryHistory());
  expect(screen.getByText('Sample Chart')).toBeInTheDocument();
});

test('shows the download icon in the chart export menu item', async () => {
  renderCard(createMemoryHistory());
  fireEvent.click(screen.getByTestId('chart-card-menu'));
  const exportButton = await screen.findByTestId('chart-list-export-option');
  expect(within(exportButton).getByTestId('download')).toBeInTheDocument();
});

test.each([true, false])(
  'keyboard reaches permission hints before opening the menu (soft delete=%s)',
  async enabled => {
    (isFeatureEnabled as jest.Mock).mockImplementation(
      flag => enabled && flag === FeatureFlag.SoftDelete,
    );
    renderCard(createMemoryHistory(), { user: nonEditorUser });
    const menuButton = screen.getByTestId('chart-card-menu');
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
  'soft delete %s uses the chart card permission hint for %s',
  async (enabled, verb) => {
    (isFeatureEnabled as jest.Mock).mockImplementation(
      flag => enabled && flag === FeatureFlag.SoftDelete,
    );
    renderCard(createMemoryHistory(), {
      user: nonEditorUser,
    });
    fireEvent.click(screen.getByTestId('chart-card-menu'));
    await userEvent.hover(screen.getByTestId('chart-list-delete-option'));
    const archiveButton = screen.getByTestId('chart-list-delete-option');
    expect(archiveButton).toBeDisabled();
    const editButton = screen.getByTestId('chart-list-edit-option');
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
      `You must be a chart editor in order to ${verb}.`,
    );
  },
);

test('clicking the thumbnail navigates to the chart exactly once', () => {
  // The cover is a router link and the whole card is clickable, so a click on
  // the cover used to be handled twice and pushed two identical entries. That
  // left the Back button popping the duplicate instead of returning the user to
  // the page they came from.
  const history = createMemoryHistory({
    initialEntries: ['/superset/welcome/'],
  });
  renderCard(history);
  const navigations = recordNavigations(history);

  fireEvent.click(screen.getByRole('link'));

  expect(navigations).toEqual(['PUSH /explore/?slice_id=1']);
});

test('clicking the card outside the thumbnail navigates to the chart', () => {
  const history = createMemoryHistory({
    initialEntries: ['/superset/welcome/'],
  });
  renderCard(history);
  const navigations = recordNavigations(history);

  fireEvent.click(screen.getByText('Sample Chart'));

  expect(navigations).toEqual(['PUSH /explore/?slice_id=1']);
});

test('with soft delete on, the card delete flow shows the archive dialog', async () => {
  (isFeatureEnabled as jest.Mock).mockImplementation(
    flag => flag === FeatureFlag.SoftDelete,
  );
  renderCard(createMemoryHistory(), { user: adminUser });

  fireEvent.click(screen.getByTestId('chart-card-menu'));
  fireEvent.click(await screen.findByText('Archive'));

  const dialog = await screen.findByRole('dialog');
  expect(
    within(dialog).getByText('Sample Chart').parentElement,
  ).toHaveTextContent('Archive Sample Chart?');
  // The body comes from the shared soft-delete copy module; its exact
  // wording evolves there (location hint, retention clause), so pin the
  // stable prefix rather than a full sentence.
  expect(
    within(dialog).getByText(/This chart will be moved to Recently Archived/),
  ).toBeInTheDocument();
  expect(
    within(dialog).getByRole('button', { name: 'Archive' }),
  ).toBeInTheDocument();
  // Recoverable deletes drop the type-DELETE friction.
  expect(
    within(dialog).queryByTestId('delete-modal-input'),
  ).not.toBeInTheDocument();
});

test('with soft delete off, the card delete dialog is the permanent-delete one', async () => {
  (isFeatureEnabled as jest.Mock).mockReturnValue(false);
  renderCard(createMemoryHistory(), { user: adminUser });

  fireEvent.click(screen.getByTestId('chart-card-menu'));
  fireEvent.click(await screen.findByText('Delete'));

  const dialog = await screen.findByRole('dialog');
  expect(within(dialog).getByText('Please confirm')).toBeInTheDocument();
  expect(
    within(dialog).getByText(/Are you sure you want to delete/),
  ).toBeInTheDocument();
  expect(within(dialog).getByTestId('delete-modal-input')).toBeInTheDocument();
});

test.each(['تقرير المبيعات حسب المنطقة', 'Sales overview'])(
  'archive title isolates the object name %s',
  async name => {
    (isFeatureEnabled as jest.Mock).mockImplementation(
      flag => flag === FeatureFlag.SoftDelete,
    );
    renderCard(createMemoryHistory(), {
      user: adminUser,
      chart: { ...mockChart, slice_name: name },
    });
    fireEvent.click(screen.getByTestId('chart-card-menu'));
    fireEvent.click(await screen.findByText('Archive'));
    const dialog = await screen.findByRole('dialog');
    const isolatedName = within(dialog).getByText(name);
    expect(isolatedName.tagName).toBe('BDI');
    expect(isolatedName).toHaveAttribute('dir', 'auto');
    expect(isolatedName.parentElement).toHaveTextContent(`Archive ${name}?`);
  },
);

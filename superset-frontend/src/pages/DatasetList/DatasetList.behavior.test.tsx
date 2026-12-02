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
import fetchMock from 'fetch-mock';
import rison from 'rison';
import { ComponentType } from 'react';
import { FeatureFlag } from '@superset-ui/core';
import { getItem, LocalStorageKeys } from 'src/utils/localStorageHelpers';
import { mockUserSubjectsBootstrapData } from 'spec/helpers/mockBootstrapData';
import {
  setupMocks,
  setupApiPermissions,
  mockReadOnlyUser,
  renderDatasetList,
  waitForDatasetsPageReady,
  mockAdminUser,
  mockEditorUser,
  mockWriteUser,
  mockDatasets,
  setupDeleteMocks,
  mockRelatedCharts,
  mockRelatedDashboards,
  mockHandleResourceExport,
  mockDatasetListEndpoints,
  API_ENDPOINTS,
} from './DatasetList.testHelpers';

jest.mock('src/utils/export');

test('semantic writer without Dataset write cannot bulk delete ordinary rows', async () => {
  setupApiPermissions(['can_read']);
  const semanticView = {
    ...mockDatasets[0],
    id: 99,
    table_name: 'semantic_orders',
    kind: 'semantic_view',
    can_modify: true,
  };
  mockDatasetListEndpoints({
    result: [mockDatasets[0], semanticView],
    count: 2,
  });
  const addDangerToast = jest.fn();
  renderDatasetList(mockReadOnlyUser, { addDangerToast });
  await screen.findByText('semantic_orders');
  await userEvent.click(screen.getByRole('button', { name: /bulk select/i }));
  for (const name of [mockDatasets[0].table_name, 'semantic_orders']) {
    const row = screen.getByText(name).closest('tr');
    await userEvent.click(within(row!).getByRole('checkbox'));
  }
  fetchMock.clearHistory();
  await userEvent.click(
    within(screen.getByTestId('bulk-select-controls')).getByRole('button', {
      name: 'Delete',
    }),
  );
  expect(addDangerToast).toHaveBeenCalledWith(
    expect.stringContaining('You must be a dataset editor in order to delete.'),
  );
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(fetchMock.callHistory.calls()).toHaveLength(0);
});

test.each(['semantic', 'mixed semantic'])(
  'bulk delete refuses an ineligible %s selection without a request',
  async kind => {
    const blocked = {
      ...mockDatasets[0],
      id: 99,
      table_name: 'blocked_row',
      kind: 'semantic_view',
      can_modify: false,
      editors: [],
    };
    const allowed = { ...mockDatasets[0], table_name: 'allowed_row' };
    const rows = kind.startsWith('mixed') ? [blocked, allowed] : [blocked];
    mockDatasetListEndpoints({ result: rows, count: rows.length });
    const addDangerToast = jest.fn();
    renderDatasetList(
      kind.startsWith('mixed') ? mockEditorUser : mockWriteUser,
      {
        addDangerToast,
      },
    );
    await screen.findByText('blocked_row');
    await userEvent.click(screen.getByRole('button', { name: /bulk select/i }));
    for (const row of rows) {
      await userEvent.click(
        within(screen.getByText(row.table_name).closest('tr')!).getByRole(
          'checkbox',
        ),
      );
    }
    fetchMock.clearHistory();
    await userEvent.click(
      within(screen.getByTestId('bulk-select-controls')).getByRole('button', {
        name: 'Delete',
      }),
    );
    expect(addDangerToast).toHaveBeenCalledWith(
      expect.stringContaining(
        'You do not have permission to modify this semantic view.',
      ),
    );
    expect(addDangerToast).toHaveBeenCalledWith(
      expect.stringContaining(
        'Deselect the items you cannot modify and try again.',
      ),
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(fetchMock.callHistory.calls()).toHaveLength(0);
    expect(
      within(screen.getByTestId('bulk-select-controls')).getByRole('button', {
        name: 'Export',
      }),
    ).toBeEnabled();
    await userEvent.click(
      within(screen.getByTestId('bulk-select-controls')).getByRole('button', {
        name: 'Export',
      }),
    );
    const exportIds = rows
      .filter(row => row.kind !== 'semantic_view')
      .map(row => row.id);
    if (exportIds.length) {
      expect(mockHandleResourceExport).toHaveBeenCalledWith(
        'dataset',
        exportIds,
        expect.any(Function),
      );
    } else {
      expect(mockHandleResourceExport).not.toHaveBeenCalled();
      expect(addDangerToast).toHaveBeenCalledWith(
        expect.stringContaining(
          'Exporting semantic views is not supported yet.',
        ),
      );
    }
  },
);

test.each([
  ['editor', mockEditorUser, false],
  ['dataset writer checked by server', mockWriteUser, false],
  ['admin', mockAdminUser, false],
  ['admin mixed', mockAdminUser, true],
  ['creator mixed', mockEditorUser, true],
] as const)(
  'bulk delete permits an eligible %s selection',
  async (_label, user, semantic) => {
    const rows = [
      mockDatasets[0],
      ...(semantic
        ? [
            {
              ...mockDatasets[0],
              id: 99,
              table_name: 'semantic_orders',
              kind: 'semantic_view',
              can_modify: true,
              editors: [],
            },
          ]
        : []),
    ];
    mockDatasetListEndpoints({ result: rows, count: rows.length });
    const addDangerToast = jest.fn();
    renderDatasetList(user, { addDangerToast });
    await screen.findByText(rows[0].table_name);
    await userEvent.click(screen.getByRole('button', { name: /bulk select/i }));
    for (const row of rows) {
      await userEvent.click(
        within(screen.getByText(row.table_name).closest('tr')!).getByRole(
          'checkbox',
        ),
      );
    }
    await userEvent.click(
      within(screen.getByTestId('bulk-select-controls')).getByRole('button', {
        name: 'Delete',
      }),
    );
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    expect(addDangerToast).not.toHaveBeenCalled();
  },
);

jest.mock('src/utils/getBootstrapData', () =>
  mockUserSubjectsBootstrapData([1]),
);

// Mock withToasts HOC to be a passthrough so we can spy on toast calls
jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: <P extends object>(Component: ComponentType<P>) => Component,
}));

// Increase default timeout for tests that involve multiple async operations
jest.setTimeout(15000);

const originalFlags = window.featureFlags;

beforeEach(() => {
  setupMocks();
  jest.clearAllMocks();
});

afterEach(async () => {
  // Flush pending React state updates within act() to prevent warnings
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 0));
  });

  // Restore real timers in case a test threw early
  jest.useRealTimers();

  // Reset browser history state to prevent query params leaking between tests
  window.history.replaceState({}, '', '/');

  fetchMock.clearHistory();
  fetchMock.removeRoutes();
  jest.restoreAllMocks();
  window.featureFlags = originalFlags;
  localStorage.removeItem(LocalStorageKeys.LastArchivedType);
});

test('single semantic view delete displays the counted dependency conflict', async () => {
  const view = {
    ...mockDatasets[0],
    id: 99,
    table_name: 'orders_semantic',
    kind: 'semantic_view',

    can_modify: true,
  };
  const reason =
    'Semantic source is used by 25 dependent assets and cannot be deleted. 3 dependent assets are archived. Go to Recently Archived to restore and repoint archived assets, or delete them permanently, or ask an admin for help.';
  const addDangerToast = jest.fn();
  mockDatasetListEndpoints({ result: [view], count: 1 });
  fetchMock.delete('glob:*/api/v1/semantic_view/99', {
    status: 409,
    body: { message: reason, total: 25, archived_count: 3 },
  });
  renderDatasetList(mockAdminUser, {
    addDangerToast,
    addSuccessToast: jest.fn(),
  });
  await screen.findByText(view.table_name);
  await userEvent.click(screen.getByTestId('dataset-row-delete'));
  const modal = await screen.findByRole('dialog');
  expect(modal).toHaveTextContent('This cannot be undone.');
  expect(modal).not.toHaveTextContent('Deletion is blocked');
  await userEvent.type(
    within(modal).getByTestId('delete-modal-input'),
    'DELETE',
  );
  await userEvent.click(within(modal).getByRole('button', { name: 'Delete' }));
  const alert = await within(modal).findByRole('alert');
  expect(alert).toHaveTextContent('25 dependent assets');
  expect(alert).toHaveTextContent('3 archived');
  expect(
    within(alert).getByRole('link', { name: 'Recently Archived' }),
  ).toHaveAttribute('href', '/archived/');
  expect(within(modal).getByTestId('delete-modal-input')).toHaveValue('DELETE');
  expect(addDangerToast).not.toHaveBeenCalled();
  await userEvent.click(within(modal).getByRole('button', { name: 'Cancel' }));
  await userEvent.click(screen.getByTestId('dataset-row-delete'));
  await screen.findByRole('dialog');
  expect(
    within(screen.getByRole('dialog')).queryByRole('alert'),
  ).not.toBeInTheDocument();
  expect(
    within(screen.getByRole('dialog')).getByTestId('delete-modal-input'),
  ).toHaveValue('');
});

test.each([
  [0, 'will show an error until it is restored', false],
  [1, 'An alert or report uses this semantic view', true],
] as const)(
  'single semantic view archive shows its impact (%s blocking reports)',
  async (blockingTotal, expected, blocked) => {
    window.featureFlags = {
      ...window.featureFlags,
      [FeatureFlag.SoftDelete]: true,
    };
    const view = {
      ...mockDatasets[0],
      id: 99,
      table_name: 'orders_semantic',
      kind: 'semantic_view',
      can_modify: true,
    };
    const addSuccessToast = jest.fn();
    mockDatasetListEndpoints({ result: [view], count: 1 });
    fetchMock.get('glob:*/api/v1/semantic_view/99/related_objects', {
      total: 2,
      dependents: [],
      inaccessible_count: 0,
      archived_count: 0,
      blocking_reports: {
        total: blockingTotal,
        dependents: blockingTotal
          ? [{ type: 'report', id: 5, name: 'Weekly', archived: false }]
          : [],
        inaccessible_count: 0,
      },
    });
    fetchMock.delete('glob:*/api/v1/semantic_view/99', { message: 'OK' });
    renderDatasetList(mockAdminUser, {
      addDangerToast: jest.fn(),
      addSuccessToast,
    });
    await screen.findByText(view.table_name);
    await userEvent.click(screen.getByTestId('dataset-row-delete'));
    const modal = await screen.findByRole('dialog');
    expect(modal).toHaveTextContent('moved to Recently Archived');
    await within(modal).findByText(new RegExp(expected));
    expect(
      within(modal).queryByTestId('delete-modal-input'),
    ).not.toBeInTheDocument();
    const archive = within(modal).getByRole('button', { name: 'Archive' });
    if (blocked) {
      expect(archive).toBeDisabled();
      return;
    }
    await userEvent.click(archive);
    await waitFor(() =>
      expect(addSuccessToast).toHaveBeenCalledWith(
        expect.stringContaining('Archived: orders_semantic'),
        { allowHtml: true },
      ),
    );
    expect(getItem(LocalStorageKeys.LastArchivedType, null)).toBe(
      'semantic_view',
    );
  },
);

test('a late impact answer for another view is ignored', async () => {
  window.featureFlags = {
    ...window.featureFlags,
    [FeatureFlag.SoftDelete]: true,
  };
  const base = { ...mockDatasets[0], kind: 'semantic_view', can_modify: true };
  const first = { ...base, id: 98, table_name: 'first_semantic' };
  const second = { ...base, id: 99, table_name: 'second_semantic' };
  const impact = (blockingTotal: number) => ({
    total: 2,
    dependents: [],
    inaccessible_count: 0,
    archived_count: 0,
    blocking_reports: {
      total: blockingTotal,
      dependents: blockingTotal
        ? [{ type: 'report', id: 5, name: 'Weekly', archived: false }]
        : [],
      inaccessible_count: 0,
    },
  });
  mockDatasetListEndpoints({ result: [first, second], count: 2 });
  let answerFirst: () => void = () => {};
  const firstAnswer = new Promise<void>(resolve => {
    answerFirst = resolve;
  });
  fetchMock.get('glob:*/api/v1/semantic_view/98/related_objects', () =>
    firstAnswer.then(() => impact(1)),
  );
  fetchMock.get('glob:*/api/v1/semantic_view/99/related_objects', impact(0));
  renderDatasetList(mockAdminUser, {
    addDangerToast: jest.fn(),
    addSuccessToast: jest.fn(),
  });
  await screen.findByText(first.table_name);
  const deletes = screen.getAllByTestId('dataset-row-delete');

  await userEvent.click(deletes[0]);
  const firstModal = await screen.findByRole('dialog');
  await userEvent.click(
    within(firstModal).getByRole('button', { name: 'Cancel' }),
  );
  await userEvent.click(deletes[1]);
  const modal = await screen.findByRole('dialog');
  await within(modal).findByText(/will show an error until it is restored/);
  await act(async () => {
    answerFirst();
    await fetchMock.callHistory.flush(true);
  });

  expect(modal).not.toHaveTextContent('An alert or report uses this');
  expect(within(modal).getByRole('button', { name: 'Archive' })).toBeEnabled();
});

test('a failed impact check is said, and a server refusal blocks the retry', async () => {
  window.featureFlags = {
    ...window.featureFlags,
    [FeatureFlag.SoftDelete]: true,
  };
  const view = {
    ...mockDatasets[0],
    id: 99,
    table_name: 'orders_semantic',
    kind: 'semantic_view',
    can_modify: true,
  };
  mockDatasetListEndpoints({ result: [view], count: 1 });
  fetchMock.get('glob:*/api/v1/semantic_view/99/related_objects', 500);
  fetchMock.delete('glob:*/api/v1/semantic_view/99', {
    status: 409,
    body: { message: 'An alert uses this view', total: 1, archived_count: 0 },
  });
  renderDatasetList(mockAdminUser, {
    addDangerToast: jest.fn(),
    addSuccessToast: jest.fn(),
  });
  await screen.findByText(view.table_name);
  await userEvent.click(screen.getByTestId('dataset-row-delete'));
  const modal = await screen.findByRole('dialog');

  await within(modal).findByText(
    /could not check which charts and dashboards use this semantic view/i,
  );
  const archive = within(modal).getByRole('button', { name: 'Archive' });
  expect(archive).toBeEnabled();
  await userEvent.click(archive);

  await within(modal).findByRole('alert');
  expect(within(modal).getByRole('button', { name: 'Archive' })).toBeDisabled();
});

test('single semantic view delete names its blockers, including archived ones', async () => {
  const view = {
    ...mockDatasets[0],
    id: 99,
    table_name: 'orders_semantic',
    kind: 'semantic_view',

    can_modify: true,
  };
  mockDatasetListEndpoints({ result: [view], count: 1 });
  fetchMock.delete('glob:*/api/v1/semantic_view/99', {
    status: 409,
    body: {
      message: 'blocked',
      total: 6,
      archived_count: 1,
      inaccessible_count: 2,
      dependents: [
        { type: 'chart', id: 7, name: 'Revenue chart', archived: false },
        { type: 'dashboard', id: 8, name: 'Old board', archived: true },
        { type: 'dashboard', id: 9, name: 'Live board', archived: false },
      ],
    },
  });
  renderDatasetList(mockAdminUser, {
    addDangerToast: jest.fn(),
    addSuccessToast: jest.fn(),
  });
  await screen.findByText(view.table_name);
  await userEvent.click(screen.getByTestId('dataset-row-delete'));
  const modal = await screen.findByRole('dialog');
  await userEvent.type(
    within(modal).getByTestId('delete-modal-input'),
    'DELETE',
  );
  await userEvent.click(within(modal).getByRole('button', { name: 'Delete' }));
  const alert = await within(modal).findByRole('alert');
  expect(
    within(alert).getByRole('link', { name: 'Revenue chart' }),
  ).toHaveAttribute('href', '/explore/?slice_id=7');
  expect(alert).toHaveTextContent('Old board (archived dashboard)');
  expect(
    within(alert).getByRole('link', { name: 'Live board' }),
  ).toHaveAttribute('href', '/dashboard/9/');
  expect(
    within(alert).queryByRole('link', { name: 'Old board' }),
  ).not.toBeInTheDocument();
  expect(alert).toHaveTextContent('and 1 more');
  expect(alert).toHaveTextContent(
    "2 dependent assets are ones you can't see. Ask an admin for help.",
  );
});

test('mixed bulk delete names refused semantic views and their conflict reason', async () => {
  const dataset = mockDatasets[0];
  const semanticView = {
    ...mockDatasets[1],
    id: 99,
    table_name: 'orders_semantic',
    kind: 'semantic_view',

    can_modify: true,
    editors: [],
  };
  const secondView = { ...semanticView, id: 100, table_name: 'other_semantic' };
  const addDangerToast = jest.fn();
  const reason =
    'Semantic source is used by 4 dependent assets and cannot be deleted. 1 dependent asset is archived. Go to Recently Archived to restore and repoint archived assets, or delete them permanently, or ask an admin for help.';
  mockDatasetListEndpoints({
    result: [dataset, semanticView, secondView],
    count: 3,
  });
  fetchMock.get(API_ENDPOINTS.DATASET_BULK_RELATED_OBJECTS, {
    charts: { count: 0, result: [] },
    dashboards: { count: 0, result: [] },
  });
  fetchMock.delete(API_ENDPOINTS.DATASET_BULK_DELETE, { message: 'OK' });
  fetchMock.delete('glob:*/api/v1/semantic_view/?q=*', {
    status: 409,
    body: {
      message: reason,
      total: 4,
      archived_count: 1,
      dependents: [
        { type: 'chart', id: 7, name: 'Revenue chart', archived: false },
        { type: 'dashboard', id: 8, name: 'Other dashboard', archived: false },
      ],
      inaccessible_count: 2,
      blocked_view_ids: [99, 100],
      blocked_views: [
        {
          id: 99,
          total: 3,
          archived_count: 1,
          inaccessible_count: 2,
          dependents: [
            { type: 'chart', id: 7, name: 'Revenue chart', archived: false },
          ],
        },
        {
          id: 100,
          total: 1,
          archived_count: 0,
          inaccessible_count: 0,
          dependents: [
            {
              type: 'dashboard',
              id: 8,
              name: 'Other dashboard',
              archived: false,
            },
          ],
        },
      ],
    },
  });
  renderDatasetList(mockAdminUser, {
    addDangerToast,
    addSuccessToast: jest.fn(),
  });
  await screen.findByText(semanticView.table_name);
  await userEvent.click(screen.getByRole('button', { name: /bulk select/i }));
  const table = screen.getByTestId('listview-table');
  for (const name of [
    dataset.table_name,
    semanticView.table_name,
    secondView.table_name,
  ]) {
    const cell = await within(table).findByText(name);
    await userEvent.click(within(cell.closest('tr')!).getByRole('checkbox'));
  }
  await waitFor(() =>
    expect(screen.getByTestId('bulk-select-copy')).toHaveTextContent(
      '3 Selected',
    ),
  );
  await userEvent.click(
    within(screen.getByTestId('bulk-select-controls')).getByRole('button', {
      name: 'Delete',
    }),
  );
  const modal = await screen.findByRole('dialog');
  await userEvent.type(
    within(modal).getByTestId('delete-modal-input'),
    'DELETE',
  );
  await userEvent.click(within(modal).getByRole('button', { name: 'Delete' }));
  const refusal = await screen.findByRole('dialog', {
    name: 'Cannot delete semantic views',
  });
  const first = within(refusal).getByRole('region', {
    name: 'orders_semantic',
  });
  const second = within(refusal).getByRole('region', {
    name: 'other_semantic',
  });
  expect(first).not.toHaveTextContent('Other dashboard');
  expect(second).toHaveTextContent('Other dashboard');
  expect(second).not.toHaveTextContent('Revenue chart');
  expect(second).not.toHaveTextContent("can't see");
  expect(
    within(refusal).getByRole('link', { name: 'Revenue chart' }),
  ).toHaveAttribute('href', '/explore/?slice_id=7');
  expect(refusal).toHaveTextContent(
    "2 dependent assets are ones you can't see. Ask an admin for help.",
  );
  expect(
    within(refusal).queryByRole('button', { name: 'Delete' }),
  ).not.toBeInTheDocument();
  expect(addDangerToast).not.toHaveBeenCalled();
  expect(
    fetchMock.callHistory.calls(API_ENDPOINTS.DATASET_BULK_DELETE, {
      method: 'DELETE',
    }),
  ).toHaveLength(1);
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/semantic_view/?q=*'),
  ).toHaveLength(1);
});

test.each([200, 409, 403, 404, 422, 'network'] as const)(
  'refused bulk delete offers only the other view and handles retry %s',
  async status => {
    window.featureFlags = {
      ...window.featureFlags,
      [FeatureFlag.SoftDelete]: true,
      // Semantic views are listed only by the combined datasource API.
      [FeatureFlag.SemanticLayers]: true,
    };
    const views = [
      {
        ...mockDatasets[0],
        id: 98,
        table_name: 'blocked_view',
        kind: 'semantic_view',

        can_modify: true,
      },
      {
        ...mockDatasets[1],
        id: 99,
        table_name: 'free_view',
        kind: 'semantic_view',

        can_modify: true,
      },
    ];
    const addSuccessToast = jest.fn();
    const addDangerToast = jest.fn();
    mockDatasetListEndpoints({ result: views, count: 2 });
    fetchMock.get(API_ENDPOINTS.DATASET_BULK_RELATED_OBJECTS, {
      charts: { count: 0, result: [] },
      dashboards: { count: 0, result: [] },
    });
    fetchMock.delete('glob:*/api/v1/semantic_view/?q=!(98,99)', {
      status: 409,
      body: {
        message: 'blocked',
        total: 2,
        blocked_view_ids: [98],
        blocked_views: [
          {
            id: 98,
            total: 2,
            inaccessible_count: 1,
            archived_count: 0,
            dependents: [
              { type: 'chart', id: 7, name: 'Retry blocker', archived: false },
            ],
          },
        ],
      },
    });
    fetchMock.delete(
      'glob:*/api/v1/semantic_view/?q=!(99)',
      status === 'network'
        ? { throws: new TypeError('Failed to fetch') }
        : {
            status,
            body:
              status === 200
                ? { message: 'Deleted 1 semantic view' }
                : {
                    message: 'Retry refused',
                    total: 1,
                    blocked_view_ids: [99],
                    blocked_views: [
                      {
                        id: 99,
                        total: 1,
                        archived_count: 0,
                        inaccessible_count: 0,
                        dependents: [
                          {
                            type: 'chart',
                            id: 8,
                            name: 'New blocker',
                            archived: false,
                          },
                        ],
                      },
                    ],
                  },
          },
    );
    renderDatasetList(mockAdminUser, { addDangerToast, addSuccessToast });
    await screen.findByText('free_view');
    await userEvent.click(screen.getByRole('button', { name: /bulk select/i }));
    const table = screen.getByTestId('listview-table');
    for (const name of ['blocked_view', 'free_view']) {
      const cell = await within(table).findByText(name);
      await userEvent.click(within(cell.closest('tr')!).getByRole('checkbox'));
    }
    await userEvent.click(
      within(screen.getByTestId('bulk-select-controls')).getByRole('button', {
        name: /^(Delete|Archive)$/,
      }),
    );
    const bulkModal = await screen.findByRole('dialog');
    // Semantic views archive like datasets while soft delete is on.
    expect(bulkModal).toHaveTextContent('moved to Recently Archived');
    await userEvent.click(
      within(bulkModal).getByRole('button', { name: 'Archive' }),
    );
    const retry = await screen.findByRole('dialog', {
      name: 'Archive the other semantic views?',
    });
    expect(retry).toHaveTextContent(
      'No semantic views were archived because alerts or reports depend on blocked_view. Archive the other semantic view, free_view?',
    );
    expect(
      within(retry).getByRole('link', { name: 'Retry blocker' }),
    ).toBeInTheDocument();
    expect(retry).toHaveTextContent(
      "1 dependent asset is one you can't see. Ask an admin for help.",
    );
    expect(addDangerToast).not.toHaveBeenCalled();
    const listRequests = fetchMock.callHistory.calls(
      API_ENDPOINTS.DATASOURCE_COMBINED,
    ).length;
    expect(listRequests).toBeGreaterThan(0);
    await userEvent.click(
      within(retry).getByRole('button', { name: 'Archive' }),
    );
    if (status === 200) {
      await waitFor(() =>
        expect(addSuccessToast).toHaveBeenCalledWith(
          'Archived 1 semantic view',
        ),
      );
    } else if (status === 409) {
      const refusedAgain = await screen.findByRole('dialog', {
        name: 'Cannot archive semantic views',
      });
      expect(
        within(refusedAgain).getByRole('region', { name: 'free_view' }),
      ).toHaveTextContent('New blocker');
      expect(refusedAgain).not.toHaveTextContent('blocked_view');
      expect(
        within(refusedAgain).queryByRole('button', { name: 'Delete' }),
      ).not.toBeInTheDocument();
      expect(addDangerToast).not.toHaveBeenCalled();
      expect(addSuccessToast).not.toHaveBeenCalled();
    } else {
      await waitFor(
        () =>
          expect(addDangerToast).toHaveBeenCalledWith(
            expect.stringContaining('There was an issue archiving free_view'),
          ),
        { timeout: 5000 },
      );
      expect(
        screen.queryByRole('dialog', { name: 'Cannot archive semantic views' }),
      ).not.toBeInTheDocument();
      expect(addSuccessToast).not.toHaveBeenCalled();
    }
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls(API_ENDPOINTS.DATASOURCE_COMBINED).length,
      ).toBeGreaterThan(listRequests),
    );
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/semantic_view/?q=!(99)'),
    ).toHaveLength(status === 'network' ? 4 : 1);
  },
);

test.each([false, true])(
  'refused mixed bulk delete reports datasets with SOFT_DELETE=%s',
  async softDelete => {
    window.featureFlags = {
      ...window.featureFlags,
      [FeatureFlag.SoftDelete]: softDelete,
    };
    localStorage.removeItem(LocalStorageKeys.LastArchivedType);
    const dataset = mockDatasets[0];
    const views = [
      {
        ...mockDatasets[1],
        id: 98,
        table_name: 'blocked_view',
        kind: 'semantic_view',

        can_modify: true,
      },
      {
        ...mockDatasets[2],
        id: 99,
        table_name: 'free_view',
        kind: 'semantic_view',

        can_modify: true,
      },
    ];
    const addSuccessToast = jest.fn();
    mockDatasetListEndpoints({ result: [dataset, ...views], count: 3 });
    fetchMock.get(API_ENDPOINTS.DATASET_BULK_RELATED_OBJECTS, {
      charts: { count: 0, result: [] },
      dashboards: { count: 0, result: [] },
    });
    fetchMock.delete(API_ENDPOINTS.DATASET_BULK_DELETE, { message: 'OK' });
    fetchMock.delete('glob:*/api/v1/semantic_view/?q=*', {
      status: 409,
      body: { message: 'blocked', total: 1, blocked_view_ids: [98] },
    });
    renderDatasetList(mockAdminUser, {
      addDangerToast: jest.fn(),
      addSuccessToast,
    });
    await screen.findByText('free_view');
    await userEvent.click(screen.getByRole('button', { name: /bulk select/i }));
    const table = screen.getByTestId('listview-table');
    for (const name of [dataset.table_name, 'blocked_view', 'free_view']) {
      const cell = await within(table).findByText(name);
      await userEvent.click(within(cell.closest('tr')!).getByRole('checkbox'));
    }
    await userEvent.click(
      within(screen.getByTestId('bulk-select-controls')).getByRole('button', {
        name: /^(Delete|Archive)$/,
      }),
    );
    const bulkModal = await screen.findByRole('dialog');
    if (!softDelete) {
      await userEvent.type(
        within(bulkModal).getByTestId('delete-modal-input'),
        'DELETE',
      );
    }
    await userEvent.click(
      within(bulkModal).getByRole('button', {
        name: softDelete ? 'Archive' : 'Delete',
      }),
    );
    const retry = await screen.findByRole('dialog', {
      name: softDelete
        ? 'Archive the other semantic views?'
        : 'Delete the other semantic views?',
    });
    expect(retry).toHaveTextContent(
      softDelete
        ? 'No semantic views were archived'
        : 'No semantic views were deleted',
    );
    expect(retry).not.toHaveTextContent('Nothing was deleted');
    if (softDelete) {
      expect(addSuccessToast).toHaveBeenCalledWith(
        expect.stringContaining(
          'Archived 1 item(s) <a href="/archived/?type=dataset">View in Recently Archived',
        ),
        { allowHtml: true },
      );
      expect(getItem(LocalStorageKeys.LastArchivedType, null)).toBe('dataset');
    } else {
      expect(addSuccessToast.mock.calls[0][0]).toBe('Deleted 1 item(s)');
      expect(getItem(LocalStorageKeys.LastArchivedType, null)).toBeNull();
    }
  },
);

test.each([403, 404, 422, 'network'] as const)(
  'bulk semantic delete reports %s as a toast, not a dependency refusal',
  async status => {
    const views = [98, 99].map(id => ({
      ...mockDatasets[0],
      id,
      table_name: `view_${id}`,
      kind: 'semantic_view',

      can_modify: true,
    }));
    const addDangerToast = jest.fn();
    const addSuccessToast = jest.fn();
    mockDatasetListEndpoints({ result: views, count: 2 });
    fetchMock.delete(
      'glob:*/api/v1/semantic_view/?q=*',
      status === 'network'
        ? { throws: new TypeError('Failed to fetch') }
        : { status, body: { message: 'Delete failed' } },
    );
    renderDatasetList(mockAdminUser, { addDangerToast, addSuccessToast });
    await screen.findByText('view_98');
    await userEvent.click(screen.getByRole('button', { name: /bulk select/i }));
    const table = screen.getByTestId('listview-table');
    for (const view of views) {
      const cell = within(table).getByText(view.table_name);
      await userEvent.click(within(cell.closest('tr')!).getByRole('checkbox'));
    }
    await userEvent.click(
      within(screen.getByTestId('bulk-select-controls')).getByRole('button', {
        name: 'Delete',
      }),
    );
    const modal = await screen.findByRole('dialog');
    await userEvent.type(
      within(modal).getByTestId('delete-modal-input'),
      'DELETE',
    );
    await userEvent.click(
      within(modal).getByRole('button', { name: 'Delete' }),
    );
    await waitFor(
      () =>
        expect(addDangerToast).toHaveBeenCalledWith(
          expect.stringContaining(
            'There was an issue deleting view_98, view_99:',
          ),
        ),
      { timeout: 5000 },
    );
    expect(
      screen.queryByRole('dialog', { name: 'Cannot delete semantic views' }),
    ).not.toBeInTheDocument();
    expect(addSuccessToast).not.toHaveBeenCalled();
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/semantic_view/?q=*'),
    ).toHaveLength(status === 'network' ? 4 : 1);
  },
);

test('typing in search updates the input value correctly', async () => {
  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByTestId('search-filter-container')).toBeInTheDocument();
  });

  const searchContainer = screen.getByTestId('search-filter-container');
  const searchInput = within(searchContainer).getByRole('textbox');

  // Type search query
  await userEvent.type(searchInput, 'sales');

  // Verify input value is updated
  await waitFor(() => {
    expect(searchInput).toHaveValue('sales');
  });
});

test('typing in search triggers debounced API call with search filter', async () => {
  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByTestId('search-filter-container')).toBeInTheDocument();
  });

  const searchContainer = screen.getByTestId('search-filter-container');
  const searchInput = within(searchContainer).getByRole('textbox');

  // Record initial API calls
  const initialCallCount = fetchMock.callHistory.calls(
    API_ENDPOINTS.DATASETS,
  ).length;

  // Type search query and submit with Enter to trigger the debounced fetch
  await userEvent.type(searchInput, 'sales{enter}');

  // Wait for debounced API call
  await waitFor(
    () => {
      const calls = fetchMock.callHistory.calls(API_ENDPOINTS.DATASETS);
      expect(calls.length).toBeGreaterThan(initialCallCount);
    },
    { timeout: 5000 },
  );

  // Verify the latest API call includes search filter in URL
  const calls = fetchMock.callHistory.calls(API_ENDPOINTS.DATASETS);
  const latestCall = calls[calls.length - 1];
  const { url } = latestCall;

  // URL should contain filters parameter with search term
  expect(url).toContain('filters');
  const risonPayload = new URL(url, 'http://localhost').searchParams.get('q');
  expect(risonPayload).toBeTruthy();
  // searchParams.get() already URL-decodes, so pass directly to rison.decode
  const decoded = rison.decode(risonPayload!) as Record<string, unknown>;
  const filters = Array.isArray(decoded?.filters) ? decoded.filters : [];
  const hasSalesFilter = filters.some(
    (filter: Record<string, unknown>) =>
      typeof filter?.value === 'string' &&
      filter.value.toLowerCase().includes('sales'),
  );
  expect(hasSalesFilter).toBe(true);
});

test('500 error triggers danger toast with error message', async () => {
  const addDangerToast = jest.fn();

  mockDatasetListEndpoints({
    status: 500,
    body: { message: 'Internal Server Error' },
  });

  // Pass toast spy directly via props to bypass withToasts HOC
  renderDatasetList(mockAdminUser, {
    addDangerToast,
    addSuccessToast: jest.fn(),
  });

  // Verify component renders despite error
  await waitForDatasetsPageReady();

  // Verify danger toast called with error information
  await waitFor(
    () => {
      expect(addDangerToast).toHaveBeenCalled();
    },
    { timeout: 5000 },
  );

  // Verify toast message contains error keywords
  expect(addDangerToast.mock.calls.length).toBeGreaterThan(0);
  const toastMessage = String(addDangerToast.mock.calls[0][0]);
  expect(
    toastMessage.includes('error') ||
      toastMessage.includes('Error') ||
      toastMessage.includes('500') ||
      toastMessage.includes('Internal Server'),
  ).toBe(true);
});

test('network timeout triggers danger toast', async () => {
  const addDangerToast = jest.fn();

  mockDatasetListEndpoints({
    throws: new Error('Network timeout'),
  });

  // Pass toast spy directly via props to bypass withToasts HOC
  renderDatasetList(mockAdminUser, {
    addDangerToast,
    addSuccessToast: jest.fn(),
  });

  // Verify component renders despite error
  await waitForDatasetsPageReady();

  // Verify danger toast called with timeout message
  await waitFor(
    () => {
      expect(addDangerToast).toHaveBeenCalled();
    },
    { timeout: 5000 },
  );

  // Verify toast message contains timeout/network keywords
  expect(addDangerToast.mock.calls.length).toBeGreaterThan(0);
  const toastMessage = String(addDangerToast.mock.calls[0][0]);
  expect(
    toastMessage.includes('timeout') ||
      toastMessage.includes('Timeout') ||
      toastMessage.includes('network') ||
      toastMessage.includes('Network') ||
      toastMessage.includes('error'),
  ).toBe(true);
});

test('clicking delete opens modal with related objects count', async () => {
  const datasetToDelete = mockDatasets[0];

  // Set up delete mocks
  setupDeleteMocks(datasetToDelete.id);

  mockDatasetListEndpoints({
    result: [datasetToDelete],
    count: 1,
  });

  renderDatasetList(mockAdminUser);

  // Wait for dataset to render
  await waitFor(() => {
    expect(screen.getByText(datasetToDelete.table_name)).toBeInTheDocument();
  });

  // Find and click delete button in the row
  const table = screen.getByTestId('listview-table');
  const datasetRow = within(table)
    .getAllByRole('row')
    .find(row => within(row).queryByText(datasetToDelete.table_name));
  expect(datasetRow).toBeTruthy();
  await userEvent.hover(datasetRow!);
  const deleteButton = within(datasetRow!).getByTestId('delete');

  await userEvent.click(deleteButton);

  // Verify modal opens with related objects
  const modal = await screen.findByRole('dialog');
  expect(modal).toBeInTheDocument();

  // Check for related charts count
  expect(modal).toHaveTextContent(
    new RegExp(mockRelatedCharts.count.toString()),
  );
  // Check for related dashboards count
  expect(modal).toHaveTextContent(
    new RegExp(mockRelatedDashboards.count.toString()),
  );
});

test('clicking export calls handleResourceExport with dataset ID', async () => {
  const datasetToExport = mockDatasets[0];

  mockDatasetListEndpoints({
    result: [datasetToExport],
    count: 1,
  });

  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByText(datasetToExport.table_name)).toBeInTheDocument();
  });

  // Find and click export button
  const table = screen.getByTestId('listview-table');
  const exportButton = await within(table).findByTestId('upload');

  await userEvent.click(exportButton);

  // Verify export was called with correct ID
  await waitFor(() => {
    expect(mockHandleResourceExport).toHaveBeenCalledWith(
      'dataset',
      [datasetToExport.id],
      expect.any(Function),
    );
  });
});

test('bulk export of only semantic-view rows shows danger toast and skips export', async () => {
  const semanticView = {
    ...mockDatasets[0],
    id: 100,
    table_name: 'sl_only_view',
    kind: 'semantic_view',

    can_modify: true,
  };
  const addDangerToast = jest.fn();

  mockDatasetListEndpoints({ result: [semanticView], count: 1 });

  renderDatasetList(mockAdminUser, {
    addDangerToast,
    addSuccessToast: jest.fn(),
  });

  await waitFor(() => {
    expect(screen.getByText(semanticView.table_name)).toBeInTheDocument();
  });

  const bulkSelectButton = screen.getByRole('button', {
    name: /bulk select/i,
  });
  await userEvent.click(bulkSelectButton);

  const bulkSelectControls = await screen.findByTestId('bulk-select-controls');

  const table = screen.getByTestId('listview-table');
  await within(table).findAllByRole('checkbox');

  const row = (await within(table).findByText(semanticView.table_name)).closest(
    'tr',
  );
  expect(row).toBeInTheDocument();
  await userEvent.click(within(row!).getByRole('checkbox'));

  await waitFor(() => {
    expect(screen.getByTestId('bulk-select-copy')).toHaveTextContent(
      /1 Selected/i,
    );
  });

  const bulkExportButton = await within(bulkSelectControls).findByRole(
    'button',
    { name: /^export$/i },
  );
  await userEvent.click(bulkExportButton);

  await waitFor(() => {
    expect(addDangerToast).toHaveBeenCalled();
  });
  expect(String(addDangerToast.mock.calls[0][0])).toMatch(/semantic view/i);
  expect(mockHandleResourceExport).not.toHaveBeenCalled();
});

test('bulk export of mixed datasets and semantic views warns and exports only datasets', async () => {
  const physicalDataset = {
    ...mockDatasets[0],
    id: 1,
    table_name: 'physical_table',
    kind: 'physical',
  };
  const semanticView = {
    ...mockDatasets[1],
    id: 100,
    table_name: 'sl_mixed_view',
    kind: 'semantic_view',

    can_modify: true,
  };
  const addDangerToast = jest.fn();

  mockDatasetListEndpoints({
    result: [physicalDataset, semanticView],
    count: 2,
  });

  renderDatasetList(mockAdminUser, {
    addDangerToast,
    addSuccessToast: jest.fn(),
  });

  await waitFor(() => {
    expect(screen.getByText(physicalDataset.table_name)).toBeInTheDocument();
    expect(screen.getByText(semanticView.table_name)).toBeInTheDocument();
  });

  const bulkSelectButton = screen.getByRole('button', {
    name: /bulk select/i,
  });
  await userEvent.click(bulkSelectButton);

  const bulkSelectControls = await screen.findByTestId('bulk-select-controls');

  const table = screen.getByTestId('listview-table');
  await within(table).findAllByRole('checkbox');

  const physicalRow = (
    await within(table).findByText(physicalDataset.table_name)
  ).closest('tr');
  await userEvent.click(within(physicalRow!).getByRole('checkbox'));
  await waitFor(() => {
    expect(screen.getByTestId('bulk-select-copy')).toHaveTextContent(
      /1 Selected/i,
    );
  });

  const semanticRow = (
    await within(table).findByText(semanticView.table_name)
  ).closest('tr');
  await userEvent.click(within(semanticRow!).getByRole('checkbox'));
  await waitFor(() => {
    expect(screen.getByTestId('bulk-select-copy')).toHaveTextContent(
      /2 Selected/i,
    );
  });

  const bulkExportButton = await within(bulkSelectControls).findByRole(
    'button',
    { name: /^export$/i },
  );
  await userEvent.click(bulkExportButton);

  await waitFor(() => {
    expect(addDangerToast).toHaveBeenCalled();
  });
  expect(String(addDangerToast.mock.calls[0][0])).toMatch(/skipped/i);

  await waitFor(() => {
    expect(mockHandleResourceExport).toHaveBeenCalledWith(
      'dataset',
      [physicalDataset.id],
      expect.any(Function),
    );
  });
});

test('clicking duplicate opens modal and submits duplicate request', async () => {
  const datasetToDuplicate = {
    ...mockDatasets[1],
    kind: 'virtual',
  };

  mockDatasetListEndpoints({
    result: [datasetToDuplicate],
    count: 1,
  });

  fetchMock.post(API_ENDPOINTS.DATASET_DUPLICATE, {
    id: 999,
    table_name: 'Copy of Dataset',
  });

  const addSuccessToast = jest.fn();

  renderDatasetList(mockAdminUser, {
    addDangerToast: jest.fn(),
    addSuccessToast,
  });

  await waitFor(() => {
    expect(screen.getByText(datasetToDuplicate.table_name)).toBeInTheDocument();
  });

  // Track initial dataset list API calls BEFORE duplicate action
  const initialDatasetCallCount = fetchMock.callHistory.calls(
    API_ENDPOINTS.DATASETS,
  ).length;

  const row = screen.getByText(datasetToDuplicate.table_name).closest('tr');
  expect(row).toBeInTheDocument();

  const duplicateIcon = await within(row!).findByTestId('copy');
  const duplicateButton = duplicateIcon.closest('button') as HTMLElement | null;
  expect(duplicateButton).toBeTruthy();

  await userEvent.click(duplicateButton!);

  const modal = await screen.findByRole('dialog');
  const modalInput = within(modal).getByRole('textbox');
  await userEvent.clear(modalInput);
  await userEvent.type(modalInput, 'Copy of Dataset');

  const confirmButton = within(modal).getByRole('button', {
    name: /duplicate/i,
  });
  await userEvent.click(confirmButton);

  // Verify duplicate API was called with correct payload
  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(API_ENDPOINTS.DATASET_DUPLICATE);
    expect(calls.length).toBeGreaterThan(0);

    // Verify POST body contains correct dataset info
    const requestBody = JSON.parse(calls[0].options?.body as string);
    expect(requestBody.base_model_id).toBe(datasetToDuplicate.id);
    expect(requestBody.table_name).toBe('Copy of Dataset');
  });

  // Verify modal closes after successful duplicate
  await waitFor(() => {
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  // Verify refreshData() is called (observable via new dataset list API call)
  await waitFor(
    () => {
      const datasetCalls = fetchMock.callHistory.calls(API_ENDPOINTS.DATASETS);
      expect(datasetCalls.length).toBeGreaterThan(initialDatasetCallCount);
    },
    { timeout: 3000 },
  );

  // Note: Success toast feature not implemented (see index.tsx:718-721)
  expect(addSuccessToast).not.toHaveBeenCalled();
});

test('certified dataset shows badge and tooltip with certification details', async () => {
  const certifiedDataset = {
    ...mockDatasets[1],
    extra: JSON.stringify({
      certification: {
        certified_by: 'Data Team',
        details: 'Approved for production use',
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

  // Verify the row renders with the dataset
  const row = screen.getByText(certifiedDataset.table_name).closest('tr');
  expect(row).toBeInTheDocument();

  // Find certification badge within the row (fail-fast if not found)
  const certBadge = await within(row!).findByRole('img', {
    name: /certified/i,
  });
  expect(certBadge).toBeInTheDocument();

  // Hover to reveal tooltip
  await userEvent.hover(certBadge);

  // Wait for tooltip content to appear
  const tooltip = await screen.findByRole('tooltip');
  expect(tooltip).toBeInTheDocument();
  expect(tooltip).toHaveTextContent(/Data Team/i);
  expect(tooltip).toHaveTextContent(/Approved for production/i);
});

test('dataset with warning shows icon and tooltip with markdown content', async () => {
  const warningMessage = 'This dataset contains PII. Handle with care.';
  const datasetWithWarning = {
    ...mockDatasets[2],
    extra: JSON.stringify({
      warning_markdown: warningMessage,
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

  // Verify row exists
  const row = screen.getByText(datasetWithWarning.table_name).closest('tr');
  expect(row).toBeInTheDocument();

  // Find warning icon within the row (fail-fast if not found)
  const warningIcon = await within(row!).findByRole('img', {
    name: /warning/i,
  });
  expect(warningIcon).toBeInTheDocument();

  // Hover to reveal tooltip with markdown content
  await userEvent.hover(warningIcon);

  // Wait for tooltip to appear with warning text
  const tooltip = await screen.findByRole('tooltip');
  expect(tooltip).toBeInTheDocument();
  expect(tooltip).toHaveTextContent(/PII/i);
  expect(tooltip).toHaveTextContent(/Handle with care/i);
});

test('dataset name links to Explore with correct URL and accessible label', async () => {
  const dataset = mockDatasets[0];

  mockDatasetListEndpoints({ result: [dataset], count: 1 });

  renderDatasetList(mockAdminUser);

  await waitFor(() => {
    expect(screen.getByText(dataset.table_name)).toBeInTheDocument();
  });

  // Find the dataset row and scope the link query to it
  const row = screen.getByText(dataset.table_name).closest('tr');
  expect(row).toBeInTheDocument();

  // Find the internal link within the dataset row (fail-fast if not found)
  const exploreLink = within(row!).getByTestId('internal-link');
  expect(exploreLink).toBeInTheDocument();

  // Verify link has correct href to Explore page
  expect(exploreLink).toHaveAttribute('href', dataset.explore_url);
  expect(exploreLink).toHaveAttribute(
    'href',
    expect.stringContaining('/explore/'),
  );

  // Verify link contains dataset ID
  expect(exploreLink).toHaveAttribute(
    'href',
    expect.stringContaining(`${dataset.id}__table`),
  );
});

// Note: Component "+1" tests for state persistence through operations have been
// moved to DatasetList.listview.test.tsx where they can use the reliable selectOption helper.

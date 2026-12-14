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
import thunk from 'redux-thunk';
import createMockStore, { MockStoreEnhanced } from 'redux-mock-store';
import fetchMock from 'fetch-mock';
import {
  render,
  screen,
  fireEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import * as getBootstrapData from 'src/utils/getBootstrapData';
import { ADD_TOAST } from 'src/components/MessageToasts/actions';
import SavedQueryList from '.';

// Renders the current router pathname+search so tests can assert navigation.
function LocationDisplay() {
  const location = useLocation();
  return (
    <div data-test="location-display">{`${location.pathname}${location.search}`}</div>
  );
}

// Increase default timeout
jest.setTimeout(30000);

const mockQueries = Array.from({ length: 3 }, (_, i) => ({
  created_by: { id: i, first_name: 'user', last_name: `${i}` },
  created_on: `${i}-2020`,
  database: { database_name: `db ${i}`, id: i },
  changed_on_delta_humanized: '1 day ago',
  db_id: i,
  description: `SQL for ${i}`,
  id: i,
  label: `query ${i}`,
  schema: 'public',
  sql: `SELECT ${i} FROM table`,
  sql_tables: [{ catalog: null, schema: null, table: `${i}` }],
  tags: [],
}));

const mockUser = {
  userId: 1,
  firstName: 'admin',
  lastName: 'admin',
};

const queriesInfoEndpoint = 'glob:*/api/v1/saved_query/_info*';
const queriesEndpoint = 'glob:*/api/v1/saved_query/?*';
const queryEndpoint = 'glob:*/api/v1/saved_query/*';
const permalinkEndpoint = 'glob:*/api/v1/sqllab/permalink';

fetchMock.get(
  queriesInfoEndpoint,
  {
    permissions: ['can_write', 'can_read', 'can_export'],
  },
  { name: queriesInfoEndpoint },
);

fetchMock.get(
  queriesEndpoint,
  {
    ids: [2, 0, 1],
    result: mockQueries,
    count: mockQueries.length,
  },
  { name: queriesEndpoint },
);

fetchMock.post(permalinkEndpoint, {
  url: 'http://localhost/permalink',
});

fetchMock.delete(queryEndpoint, {}, { name: queryEndpoint });

const renderList = (props = {}, storeOverrides = {}) => {
  const store = createMockStore([thunk])({
    user: {
      ...mockUser,
      roles: {
        Admin: [
          ['can_write', 'SavedQuery'],
          ['can_sqllab', 'Superset'],
        ],
      },
    },
    ...storeOverrides,
  });
  const utils = render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <SavedQueryList user={mockUser} {...props} />
        <LocationDisplay />
      </QueryParamProvider>
    </MemoryRouter>,
    {
      useRedux: true,
      store,
    },
  );
  return { ...utils, store };
};

// Finds any dispatched toast action whose text matches, regardless of
// toast type -- the regression this guards against could resurface the
// copy confirmation as any toast variant, not just a success toast.
const findToastAction = (store: MockStoreEnhanced<unknown>, text: string) =>
  store
    .getActions()
    .find(action => action.type === ADD_TOAST && action.payload?.text === text);

beforeEach(() => {
  fetchMock.clearHistory();
});

test('renders', async () => {
  renderList();
  expect(await screen.findByText('Saved queries')).toBeInTheDocument();
});

test('names the Import button after its action', async () => {
  renderList();
  expect(
    await screen.findByRole('button', { name: 'Import queries' }),
  ).toBeInTheDocument();
});

test('shows the download icon for each saved query export action', async () => {
  renderList();
  const exportButtons = await screen.findAllByTestId('export-action');
  expect(exportButtons).toHaveLength(mockQueries.length);
  exportButtons.forEach(button =>
    expect(within(button).getByTestId('download')).toBeInTheDocument(),
  );
});

test('renders a ListView', async () => {
  renderList();
  expect(
    await screen.findByTestId('saved_query-list-view'),
  ).toBeInTheDocument();
});

test('renders query information', async () => {
  renderList();

  // Wait for list to load
  await screen.findByTestId('saved_query-list-view');

  // Wait for data to load
  await waitFor(() => {
    mockQueries.forEach(query => {
      expect(screen.getByText(query.label)).toBeInTheDocument();
      expect(
        screen.getByText(query.database.database_name),
      ).toBeInTheDocument();
      expect(screen.getAllByText(query.schema)[0]).toBeInTheDocument();
    });
  });
});

test('handles query deletion', async () => {
  renderList();

  // Wait for list to load
  await screen.findByTestId('saved_query-list-view');

  // Wait for data and find delete button
  const deleteButtons = await screen.findAllByTestId('delete-action');
  fireEvent.click(deleteButtons[0]);

  // Confirm deletion
  const deleteInput = screen.getByTestId('delete-modal-input');
  fireEvent.change(deleteInput, { target: { value: 'DELETE' } });

  const confirmButton = screen.getByTestId('modal-confirm-button');
  fireEvent.click(confirmButton);

  // Verify API call
  await waitFor(() => {
    expect(fetchMock.callHistory.calls(/saved_query\/0/)).toHaveLength(1);
  });
});

test('handles search filtering', async () => {
  renderList();

  // Wait for list to load
  await screen.findByTestId('saved_query-list-view');

  // Find and use search input
  const searchInput = screen.getByTestId('filters-search');
  fireEvent.change(searchInput, { target: { value: 'test query' } });
  fireEvent.keyDown(searchInput, { key: 'Enter' });

  // Verify API call
  await waitFor(() => {
    const lastCall = fetchMock.callHistory.lastCall(/saved_query\/\?q/);
    expect(lastCall).toBeDefined();
    expect(lastCall?.url).toContain('order_column');
    expect(lastCall?.url).toContain('page');
  });
});

test('fetches data', async () => {
  renderList();
  await waitFor(() => {
    const lastCall = fetchMock.callHistory.lastCall(/saved_query\/\?q/);
    expect(lastCall).toBeDefined();
    expect(lastCall?.url).toContain('order_column');
    expect(lastCall?.url).toContain('page');
  });
});

test('handles sorting', async () => {
  renderList();

  // Wait for list to load
  await screen.findByTestId('saved_query-list-view');

  // Find and click sort header
  const sortHeaders = screen.getAllByTestId('sort-header');
  fireEvent.click(sortHeaders[0]);

  // Verify API call includes sorting
  await waitFor(() => {
    const url = new URL(
      fetchMock.callHistory.lastCall(/saved_query\/\?q/)?.url as string,
    );
    const params = new URLSearchParams(url.search);
    const qParam = params.get('q');
    expect(qParam).toContain('order_column:label');
  });
});

test('shows/hides elements based on permissions', async () => {
  // Mock info response without write permission
  fetchMock.removeRoute(queriesInfoEndpoint);
  fetchMock.get(
    queriesInfoEndpoint,
    { permissions: ['can_read'] },
    { name: queriesInfoEndpoint },
  );

  // Mock list response
  fetchMock.removeRoute(queriesEndpoint);
  fetchMock.get(
    queriesEndpoint,
    { result: mockQueries, count: mockQueries.length },
    { name: queriesEndpoint },
  );

  renderList();

  // Wait for list to load
  await screen.findByTestId('saved_query-list-view');

  // Wait for data to load
  await waitFor(() => {
    expect(screen.getByText(mockQueries[0].label)).toBeInTheDocument();
  });

  // Verify delete buttons are not shown
  expect(screen.queryByTestId('delete-action')).not.toBeInTheDocument();
});

test('"+ Query" button pushes a router-relative path (subdirectory deployment)', async () => {
  // Simulate SUPERSET_APP_ROOT=/superset. ensureAppRoot/makeUrl read
  // applicationRoot() dynamically, so mocking it here makes the buggy code
  // path (makeUrl() around history.push) produce '/superset/sqllab?new=true'
  // instead of being a no-op. React Router's <Router basename> prefixes the
  // app root on its own, so history.push MUST receive a path without the
  // app-root prefix — otherwise navigation lands at /superset/superset/sqllab
  // and shows a blank page (sc-103661).
  const applicationRootSpy = jest
    .spyOn(getBootstrapData, 'applicationRoot')
    .mockReturnValue('/superset');

  try {
    renderList();

    await screen.findByTestId('saved_query-list-view');

    // Scope to the create button's stable data-test: /query/i also matches the
    // per-row "Query preview" and "Copy query URL" action buttons.
    const queryButton = await screen.findByTestId('add-saved-query-button');
    fireEvent.click(queryButton);

    await waitFor(() => {
      // The MemoryRouter in renderList uses the default ('/') basename, so
      // useLocation reflects exactly what history.push received. A correct
      // router-relative push produces '/sqllab?new=true'; a buggy push that
      // re-applied the app root would produce '/superset/sqllab?new=true'.
      const location = screen.getByTestId('location-display').textContent;
      expect(location).toBe('/sqllab?new=true');
    });
  } finally {
    applicationRootSpy.mockRestore();
  }
});

test('opens a saved query in SQL Lab without copying a link', async () => {
  // A prior test in this suite permanently swaps this route to read-only
  // permissions, which would hide the edit action this test depends on.
  fetchMock.removeRoute(queriesInfoEndpoint);
  fetchMock.get(
    queriesInfoEndpoint,
    { permissions: ['can_write', 'can_read', 'can_export'] },
    { name: queriesInfoEndpoint },
  );

  const clipboardCallback = jest.fn();
  const originalClipboard = { ...global.navigator.clipboard };
  // @ts-expect-error -- overriding a read-only browser API for the test
  global.navigator.clipboard = {
    write: clipboardCallback,
    writeText: clipboardCallback,
  };

  try {
    const { store } = renderList();
    await screen.findByTestId('saved_query-list-view');

    const editButtons = await screen.findAllByTestId('edit-action');
    fireEvent.click(editButtons[0]);

    await waitFor(() => {
      const location = screen.getByTestId('location-display').textContent;
      expect(location).toMatch(/^\/sqllab\?savedQueryId=\d+$/);
    });

    expect(clipboardCallback).not.toHaveBeenCalled();
    expect(findToastAction(store, 'Link Copied!')).toBeUndefined();
  } finally {
    // @ts-expect-error -- restoring the read-only browser API after the test
    global.navigator.clipboard = originalClipboard;
  }
});

test('opens a saved query from the preview modal without copying a link', async () => {
  const savedQueryDetailEndpoint = /\/api\/v1\/saved_query\/\d+$/;
  fetchMock.get(
    savedQueryDetailEndpoint,
    { result: mockQueries[0] },
    { name: 'saved-query-detail' },
  );

  const clipboardCallback = jest.fn();
  const originalClipboard = { ...global.navigator.clipboard };
  // @ts-expect-error -- overriding a read-only browser API for the test
  global.navigator.clipboard = {
    write: clipboardCallback,
    writeText: clipboardCallback,
  };

  try {
    const { store } = renderList();
    await screen.findByTestId('saved_query-list-view');

    const previewButtons = await screen.findAllByTestId('preview-action');
    fireEvent.click(previewButtons[0]);

    const openInSqlLabButton = await screen.findByTestId('open-in-sql-lab');
    fireEvent.click(openInSqlLabButton);

    await waitFor(() => {
      const location = screen.getByTestId('location-display').textContent;
      expect(location).toMatch(/^\/sqllab\?savedQueryId=\d+$/);
    });

    expect(clipboardCallback).not.toHaveBeenCalled();
    expect(findToastAction(store, 'Link Copied!')).toBeUndefined();
  } finally {
    // @ts-expect-error -- restoring the read-only browser API after the test
    global.navigator.clipboard = originalClipboard;
    fetchMock.removeRoute('saved-query-detail');
  }
});

test('copies a permalink to the clipboard when using the copy action', async () => {
  const clipboardCallback = jest.fn();
  const originalClipboard = { ...global.navigator.clipboard };
  // @ts-expect-error -- overriding a read-only browser API for the test
  global.navigator.clipboard = {
    write: clipboardCallback,
    writeText: clipboardCallback,
  };

  try {
    const { store } = renderList();
    await screen.findByTestId('saved_query-list-view');

    const copyButtons = await screen.findAllByTestId('copy-action');
    fireEvent.click(copyButtons[0]);

    await waitFor(() => {
      expect(clipboardCallback).toHaveBeenCalledWith(
        'http://localhost/permalink',
      );
    });

    await waitFor(() => {
      expect(findToastAction(store, 'Link Copied!')).toBeDefined();
    });
  } finally {
    // @ts-expect-error -- restoring the read-only browser API after the test
    global.navigator.clipboard = originalClipboard;
  }
});

test('hides every way into SQL Lab from a user without SQL Lab access', async () => {
  fetchMock.removeRoute(queriesInfoEndpoint);
  fetchMock.get(
    queriesInfoEndpoint,
    { permissions: ['can_write', 'can_read', 'can_export'] },
    { name: queriesInfoEndpoint },
  );
  fetchMock.get(
    /\/api\/v1\/saved_query\/\d+$/,
    { result: mockQueries[0] },
    { name: 'saved-query-detail' },
  );

  try {
    renderList(
      {},
      {
        user: {
          ...mockUser,
          roles: { Custom: [['can_write', 'SavedQuery']] },
        },
      },
    );
    const name = await screen.findByText(mockQueries[0].label);

    expect(name.closest('a')).toBeNull();
    expect(
      screen.queryByTestId('add-saved-query-button'),
    ).not.toBeInTheDocument();
    expect(screen.queryByTestId('edit-action')).not.toBeInTheDocument();

    fireEvent.click((await screen.findAllByTestId('preview-action'))[0]);
    expect(await screen.findByText('Query name')).toBeInTheDocument();
    expect(screen.queryByTestId('open-in-sql-lab')).not.toBeInTheDocument();
  } finally {
    fetchMock.removeRoute('saved-query-detail');
  }
});

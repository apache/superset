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
import { act, render, screen, waitFor } from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Switch, useHistory } from 'react-router-dom';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import rison from 'rison';
import { ListView, type ListViewProps } from './ListView';
import { ListViewFilterOperator, type ListViewFilter } from './types';
import {
  getListViewStateKey,
  SKIP_LIST_VIEW_STATE_RESTORE,
} from './useListViewStatePersistence';

const STORAGE_KEY = 'listview_state:dashboard:1';

const filters: ListViewFilter[] = [
  {
    key: 'search',
    id: 'dashboard_title',
    urlDisplay: 'search',
    Header: 'Search',
    input: 'search',
    operator: ListViewFilterOperator.TitleOrSlug,
  },
];

const listProps: Omit<ListViewProps, 'fetchData'> = {
  columns: [
    { accessor: 'id', Header: 'ID', id: 'id' },
    { accessor: 'name', Header: 'Name', id: 'name' },
    { accessor: 'dashboard_title', Header: 'Title', id: 'dashboard_title' },
  ],
  data: [{ id: 1, name: 'data 1' }],
  count: 30,
  pageSize: 10,
  loading: false,
  refreshData: jest.fn(),
  addSuccessToast: jest.fn(),
  addDangerToast: jest.fn(),
  filters,
  renderCard: () => <div>card</div>,
  initialSort: [{ id: 'name', desc: false }],
};

// Like the app's QueryParamProvider options (see src/views/RootContextProviders),
// which use query-string with `encode: false`.
const queryParamOptions = {
  searchStringToObject: (search: string) =>
    Object.fromEntries(new URLSearchParams(search)),
  objectToSearchString: (object: Record<string, any>) =>
    Object.entries(object)
      .filter(([, value]) => value !== undefined)
      .map(([key, value]) => `${key}=${value}`)
      .join('&'),
};

let history: ReturnType<typeof useHistory>;
function HistorySpy() {
  history = useHistory();
  return null;
}

function renderApp(
  initialEntry: string,
  stateStorageKey = getListViewStateKey('dashboard', 1),
) {
  const fetchData = jest.fn();
  render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <QueryParamProvider
        adapter={ReactRouter5Adapter}
        options={queryParamOptions}
      >
        <HistorySpy />
        <Switch>
          <Route path="/list">
            <ListView
              {...listProps}
              fetchData={fetchData}
              stateStorageKey={stateStorageKey}
            />
          </Route>
          <Route path="/other">
            <div>other page</div>
          </Route>
        </Switch>
      </QueryParamProvider>
    </MemoryRouter>,
    { useRedux: true },
  );
  return { fetchData };
}

const search = (): Record<string, string | undefined> =>
  Object.fromEntries(new URLSearchParams(history.location.search));
const saved = () => JSON.parse(sessionStorage.getItem(STORAGE_KEY) || 'null');

// Leave the list and come back the way the top menu does: a plain link to the
// list page with no query string.
const goAwayAndBack = () => {
  act(() => history.push('/other'));
  act(() => history.push('/list'));
};

beforeEach(() => {
  sessionStorage.clear();
});

test('returning without a query string restores filters, sort, page and view mode', async () => {
  renderApp(
    '/list?filters=(search:sales)&pageIndex=2&sortColumn=name&sortOrder=desc&viewMode=table',
  );
  await waitFor(() =>
    expect(saved()).toEqual({
      filters: '(search:sales)',
      pageIndex: '2',
      sortColumn: 'name',
      sortOrder: 'desc',
      viewMode: 'table',
    }),
  );

  goAwayAndBack();

  await waitFor(() =>
    expect(search()).toMatchObject({
      filters: '(search:sales)',
      pageIndex: '2',
      sortColumn: 'name',
      sortOrder: 'desc',
      viewMode: 'table',
    }),
  );
  // Restoring replaces the bare entry instead of adding one, so Back still
  // goes to the previous page.
  act(() => history.goBack());
  expect(history.location.pathname).toBe('/other');
});

test('the first fetch after a restore already uses the restored state', async () => {
  sessionStorage.setItem(
    STORAGE_KEY,
    JSON.stringify({
      filters: '(search:sales)',
      pageIndex: '1',
      sortColumn: 'name',
      sortOrder: 'desc',
    }),
  );
  const { fetchData } = renderApp('/list');

  await waitFor(() => expect(fetchData).toHaveBeenCalled());
  expect(fetchData.mock.calls[0][0]).toMatchObject({
    pageIndex: 1,
    sortBy: [{ id: 'name', desc: true }],
    filters: [
      expect.objectContaining({ id: 'dashboard_title', value: 'sales' }),
    ],
  });
});

test('a URL that carries its own list params wins over the saved state', async () => {
  sessionStorage.setItem(
    STORAGE_KEY,
    JSON.stringify({ filters: '(search:sales)', pageIndex: '3' }),
  );
  renderApp('/list?filters=(search:marketing)');

  await waitFor(() =>
    expect(search()).toMatchObject({ filters: '(search:marketing)' }),
  );
  expect(search().pageIndex).toBe('0');
  await waitFor(() =>
    expect(saved()).toMatchObject({ filters: '(search:marketing)' }),
  );
});

test('query params that are not list state are kept when restoring', async () => {
  sessionStorage.setItem(
    STORAGE_KEY,
    JSON.stringify({ filters: '(search:sales)' }),
  );
  renderApp('/list?foo=bar');

  await waitFor(() =>
    expect(search()).toMatchObject({ foo: 'bar', filters: '(search:sales)' }),
  );
});

test('clearing filters in the list clears them from the saved state', async () => {
  renderApp('/list?filters=(search:sales)&pageIndex=1');
  await waitFor(() =>
    expect(saved()).toMatchObject({ filters: '(search:sales)' }),
  );

  await userEvent.click(screen.getByRole('button', { name: 'Clear all' }));
  await waitFor(() => expect(saved()?.filters).toBeUndefined());

  goAwayAndBack();
  await waitFor(() => expect(search().pageIndex).toBe('0'));
  expect(search().filters).toBeUndefined();
});

test('saved filters for controls the list no longer has are dropped', async () => {
  sessionStorage.setItem(
    STORAGE_KEY,
    JSON.stringify({
      filters: rison.encode({ search: 'sales', removed_control: 'x' }),
      pageIndex: 'not-a-number',
      viewMode: 'bogus',
      sortColumn: 'name',
      sortOrder: 'asc',
    }),
  );
  renderApp('/list');

  await waitFor(() =>
    expect(search()).toMatchObject({
      filters: '(search:sales)',
      sortColumn: 'name',
      sortOrder: 'asc',
      pageIndex: '0',
    }),
  );
  expect(search().viewMode).not.toBe('bogus');
});

test('unreadable saved state is ignored', async () => {
  sessionStorage.setItem(STORAGE_KEY, '{not json');
  const { fetchData } = renderApp('/list');

  await waitFor(() => expect(fetchData).toHaveBeenCalled());
  expect(search().filters).toBeUndefined();
});

test('each storage key keeps its own state', async () => {
  sessionStorage.setItem(
    'listview_state:chart:1',
    JSON.stringify({ filters: '(search:charts)' }),
  );
  sessionStorage.setItem(
    'listview_state:dashboard:2',
    JSON.stringify({ filters: '(search:other-user)' }),
  );
  const { fetchData } = renderApp('/list');

  await waitFor(() => expect(fetchData).toHaveBeenCalled());
  expect(search().filters).toBeUndefined();
});

test('nothing is saved or restored without a storage key', async () => {
  sessionStorage.setItem(
    STORAGE_KEY,
    JSON.stringify({ filters: '(search:sales)' }),
  );
  const { fetchData } = renderApp('/list?pageIndex=1', '');
  await waitFor(() => expect(fetchData).toHaveBeenCalled());

  goAwayAndBack();
  await waitFor(() => expect(search().pageIndex).toBe('0'));
  expect(search().filters).toBeUndefined();
  expect(saved()).toEqual({ filters: '(search:sales)' });
  expect(getListViewStateKey('dashboard', undefined)).toBeUndefined();
});

test('switching the view mode is saved right away', async () => {
  renderApp('/list?viewMode=card');
  await waitFor(() => expect(saved()).toMatchObject({ viewMode: 'card' }));

  await userEvent.click(screen.getByRole('button', { name: 'List view' }));

  await waitFor(() => expect(search().viewMode).toBe('table'));
  await waitFor(() => expect(saved()).toMatchObject({ viewMode: 'table' }));

  goAwayAndBack();
  await waitFor(() => expect(search().viewMode).toBe('table'));
});

test.each(['R&D', 'C++', 'issue #5'])(
  'a restored search of %s keeps its value',
  async value => {
    sessionStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({ filters: rison.encode({ search: value }) }),
    );
    const { fetchData } = renderApp('/list');

    await waitFor(() => expect(fetchData).toHaveBeenCalled());
    expect(fetchData.mock.calls[0][0]).toMatchObject({
      filters: [expect.objectContaining({ id: 'dashboard_title', value })],
    });
    expect(search().filters).toBe(rison.encode({ search: value }));
    expect(history.location.search).not.toContain('#');
  },
);

test('a link that asks to skip the restore opens the list unfiltered', async () => {
  sessionStorage.setItem(
    STORAGE_KEY,
    JSON.stringify({ filters: '(search:sales)', pageIndex: '2' }),
  );
  const { fetchData } = renderApp('/other');

  act(() => history.push('/list', SKIP_LIST_VIEW_STATE_RESTORE));

  await waitFor(() => expect(fetchData).toHaveBeenCalled());
  expect(fetchData.mock.calls[0][0]).toMatchObject({ pageIndex: 0 });
  expect(fetchData.mock.calls[0][0].filters).toEqual([]);
  expect(search().filters).toBeUndefined();
  // The fresh list state replaces what was saved.
  await waitFor(() => expect(saved()?.filters).toBeUndefined());
});

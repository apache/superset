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
import {
  createStore,
  render,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import fetchMock from 'fetch-mock';
import reducerIndex from 'spec/helpers/reducerIndex';
import getBootstrapData from 'src/utils/getBootstrapData';
import { initialState } from 'src/SqlLab/fixtures';
import { Store } from 'redux';
import { RootState } from 'src/views/store';
import { SqlLabRootState } from 'src/SqlLab/types';

import PopEditorTab from '.';
import { LocationProvider } from 'src/pages/SqlLab/LocationContext';

jest.mock('src/utils/getBootstrapData', () => {
  const actual = jest.requireActual('src/utils/getBootstrapData');
  return { __esModule: true, ...actual, default: jest.fn(actual.default) };
});
const actualGetBootstrapData = jest.requireActual('src/utils/getBootstrapData')
  .default as typeof getBootstrapData;

const setup = (
  url = '/sqllab',
  overridesStore?: Store,
  overridesInitialState?: RootState,
) =>
  render(
    <MemoryRouter initialEntries={[url]}>
      <LocationProvider>
        <PopEditorTab />
      </LocationProvider>
    </MemoryRouter>,
    {
      useRedux: true,
      initialState: overridesInitialState || initialState,
      ...(overridesStore && { store: overridesStore }),
    },
  );

const getQueryEditors = (store: Store) =>
  (store.getState() as SqlLabRootState).sqlLab.queryEditors;

beforeEach(() => {
  fetchMock.get('glob:*/api/v1/database/*', {});
  fetchMock.get('glob:*/api/v1/saved_query/*', {
    result: {
      id: 2,
      database: { id: 1 },
      label: 'test',
      sql: 'SELECT * FROM test_table',
    },
  });
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  (getBootstrapData as jest.Mock).mockImplementation(actualGetBootstrapData);
});

let replaceState = jest.spyOn(window.history, 'replaceState');
beforeEach(() => {
  replaceState = jest.spyOn(window.history, 'replaceState');
});
afterEach(() => {
  replaceState.mockReset();
});

test('should handle id', async () => {
  const id = 1;
  fetchMock.get(`glob:*/api/v1/sqllab/permalink/kv:${id}`, {
    label: 'test permalink',
    sql: 'SELECT * FROM test_table',
    dbId: 1,
  });
  setup('/sqllab?id=1');
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(`glob:*/api/v1/sqllab/permalink/kv:${id}`),
    ).toHaveLength(1),
  );
  expect(replaceState).toHaveBeenCalledWith(
    expect.anything(),
    expect.anything(),
    '/sqllab',
  );
  fetchMock.clearHistory().removeRoutes();
});
test('should handle permalink', async () => {
  const key = '9sadkfl';
  fetchMock.get(`glob:*/api/v1/sqllab/permalink/${key}`, {
    label: 'test permalink',
    sql: 'SELECT * FROM test_table',
    dbId: 1,
  });
  setup('/sqllab/p/9sadkfl');
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(`glob:*/api/v1/sqllab/permalink/${key}`),
    ).toHaveLength(1),
  );
  expect(replaceState).toHaveBeenCalledWith(
    expect.anything(),
    expect.anything(),
    '/sqllab',
  );
  fetchMock.clearHistory().removeRoutes();
});
test('should handle savedQueryId', async () => {
  setup('/sqllab?savedQueryId=1');
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/saved_query/1'),
    ).toHaveLength(1),
  );
  expect(replaceState).toHaveBeenCalledWith(
    expect.anything(),
    expect.anything(),
    '/sqllab',
  );
});
test('should handle sql', () => {
  setup('/sqllab?sql=1&dbid=1');
  expect(replaceState).toHaveBeenCalledWith(
    expect.anything(),
    expect.anything(),
    '/sqllab',
  );
});
test('should flag the query editor as a dataset when isDataset is in the querystring', () => {
  const store = createStore(initialState, reducerIndex);
  setup('/sqllab?sql=1&dbid=1&isDataset=true', store);
  const editors = getQueryEditors(store);
  expect(editors[editors.length - 1].isDataset).toBe(true);
  expect(replaceState).toHaveBeenCalledWith(
    expect.anything(),
    expect.anything(),
    '/sqllab',
  );
});
test('should not flag the query editor as a dataset by default', () => {
  const store = createStore(initialState, reducerIndex);
  setup('/sqllab?sql=1&dbid=1', store);
  const editors = getQueryEditors(store);
  expect(editors[editors.length - 1].isDataset).toBe(false);
});
test('should flag the query editor as a dataset for a POSTed request', () => {
  (getBootstrapData as jest.Mock).mockImplementation(() => ({
    ...actualGetBootstrapData(),
    requested_query: { sql: '1', dbid: 1, isDataset: true },
  }));
  const store = createStore(initialState, reducerIndex);
  setup('/sqllab', store);
  const editors = getQueryEditors(store);
  expect(editors[editors.length - 1].isDataset).toBe(true);
});
test('should handle custom url params', () => {
  setup('/sqllab?sql=1&dbid=1&custom_value=str&extra_attr1=true');
  expect(replaceState).toHaveBeenCalledWith(
    expect.anything(),
    expect.anything(),
    '/sqllab?custom_value=str&extra_attr1=true',
  );
});
test('should clear loading state when saved query fetch fails', async () => {
  fetchMock.removeRoutes();
  fetchMock.get('glob:*/api/v1/database/*', {});
  fetchMock.get('glob:*/api/v1/saved_query/999', 404);
  render(
    <MemoryRouter initialEntries={['/sqllab?savedQueryId=999']}>
      <LocationProvider>
        <PopEditorTab>
          <div data-test="sql-editor">Editor content</div>
        </PopEditorTab>
      </LocationProvider>
    </MemoryRouter>,
    {
      useRedux: true,
      initialState,
    },
  );
  await waitFor(() =>
    expect(screen.getByText('Editor content')).toBeInTheDocument(),
  );
});

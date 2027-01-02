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
import { createStore } from 'redux';
import { persistSqlLabStateEnhancer } from './persistSqlLabStateEnhancer';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(() => true),
}));

const sqlLabState = (queryEditors: Record<string, unknown>[]) => ({
  sqlLab: {
    queryEditors,
    unsavedQueryEditor: {},
    editorTabLastUpdatedAt: 1,
    tabHistory: ['local-id'],
    lastUpdatedActiveTab: 'local-id',
    destroyedQueryEditors: {},
    tables: [],
    queries: {},
  },
});

const persistedQueryEditors = (queryEditors: Record<string, unknown>[]) => {
  const store = createStore(
    state => state,
    sqlLabState(queryEditors) as never,
    persistSqlLabStateEnhancer,
  );
  store.dispatch({ type: 'ANY' });
  return JSON.parse(localStorage.getItem('redux')!).sqlLab.queryEditors;
};

afterEach(() => localStorage.clear());

test('never caches a tab with a server id as local-only', () => {
  // A local-only entry is posted as a new tab on the next load, so a tab the
  // server already has would be duplicated.
  const [cached] = persistedQueryEditors([
    { id: 'local-id', tabViewId: '7', inLocalStorage: true, updatedAt: 2 },
  ]);

  expect(cached).toMatchObject({ tabViewId: '7', inLocalStorage: false });
});

test('caches a tab without a server id as local-only', () => {
  const [cached] = persistedQueryEditors([
    { id: 'local-id', inLocalStorage: true, updatedAt: 2 },
  ]);

  expect(cached.inLocalStorage).toBe(true);
});

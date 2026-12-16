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
import { createMemoryHistory } from 'history';
import { Router } from 'react-router-dom';
import { Provider } from 'react-redux';
import { configureStore } from '@reduxjs/toolkit';
import { renderHook } from '@testing-library/react-hooks';
import { TAB_TYPE } from 'src/dashboard/util/componentTypes';
import useSyncActiveTabsToUrl, {
  parseActiveTabsParam,
} from './useSyncActiveTabsToUrl';

const layout = {
  TAB_A: { id: 'TAB_A', type: TAB_TYPE, parents: ['ROOT_ID', 'TABS_1'] },
  TAB_B: { id: 'TAB_B', type: TAB_TYPE, parents: ['ROOT_ID', 'TABS_1'] },
};

function setup(
  activeTabs: string[],
  url = '/superset/dashboard/1/',
  enabled = true,
) {
  const history = createMemoryHistory({ initialEntries: [url] });
  window.history.replaceState({}, '', url);
  const store = configureStore({
    reducer: {
      dashboardState: (
        state = { activeTabs, editMode: false },
      ): { activeTabs: string[]; editMode: boolean } => state,
      dashboardLayout: (state = { present: layout }) => state,
    },
  });
  renderHook(() => useSyncActiveTabsToUrl(enabled), {
    wrapper: ({ children }: { children: React.ReactNode }) => (
      <Provider store={store}>
        <Router history={history}>{children}</Router>
      </Provider>
    ),
  });
  return history;
}

test('parseActiveTabsParam splits, trims and drops blanks', () => {
  expect(parseActiveTabsParam(' TAB_A, ,TAB_B ')).toEqual(['TAB_A', 'TAB_B']);
  expect(parseActiveTabsParam(null)).toEqual([]);
  expect(parseActiveTabsParam('')).toEqual([]);
});

test('writes the active tabs to the active_tabs URL param', () => {
  const history = setup(['TAB_A', 'TAB_B']);
  expect(new URLSearchParams(history.location.search).get('active_tabs')).toBe(
    'TAB_A,TAB_B',
  );
});

test('keeps other query params when writing active_tabs', () => {
  const history = setup(
    ['TAB_B'],
    '/superset/dashboard/1/?native_filters_key=abc',
  );
  const params = new URLSearchParams(history.location.search);
  expect(params.get('native_filters_key')).toBe('abc');
  expect(params.get('active_tabs')).toBe('TAB_B');
});

test('removes active_tabs when no tab is active', () => {
  const history = setup([], '/superset/dashboard/1/?active_tabs=TAB_A');
  expect(new URLSearchParams(history.location.search).has('active_tabs')).toBe(
    false,
  );
});

test('does nothing before the dashboard is hydrated', () => {
  const history = setup(['TAB_A'], '/superset/dashboard/1/', false);
  expect(history.location.search).toBe('');
});

test('does nothing outside the dashboard page', () => {
  const history = setup(['TAB_A'], '/superset/explore/');
  expect(history.location.search).toBe('');
});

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
import { ReactNode } from 'react';
import { Provider } from 'react-redux';
import { BrowserRouter, useHistory } from 'react-router-dom';
import { configureStore } from '@reduxjs/toolkit';
import { act, render } from '@testing-library/react';
import { applicationRoot } from 'src/utils/getBootstrapData';
import useSyncActiveTabsToUrl, {
  parseActiveTabsParam,
} from './useSyncActiveTabsToUrl';

jest.mock('src/utils/getBootstrapData', () => ({
  ...jest.requireActual('src/utils/getBootstrapData'),
  applicationRoot: jest.fn(),
}));

type TabsState = {
  activeTabs: string[];
  editMode: boolean;
};

const layout = {
  ROOT_ID: { type: 'ROOT', children: ['TABS-root'] },
  'TABS-root': {
    type: 'TABS',
    children: ['TAB-first', 'TAB-second'],
    parents: ['ROOT_ID'],
  },
  'TAB-first': {
    type: 'TAB',
    children: ['CHART-1'],
    parents: ['ROOT_ID', 'TABS-root'],
    meta: { text: 'First' },
  },
  'TAB-second': {
    type: 'TAB',
    children: ['TABS-nested'],
    parents: ['ROOT_ID', 'TABS-root'],
    meta: { text: 'Second' },
  },
  'TABS-nested': {
    type: 'TABS',
    children: ['TAB-emea', 'TAB-apac'],
    parents: ['ROOT_ID', 'TABS-root', 'TAB-second'],
  },
  'TAB-emea': {
    type: 'TAB',
    children: [],
    parents: ['ROOT_ID', 'TABS-root', 'TAB-second', 'TABS-nested'],
    meta: { text: 'EMEA' },
  },
  'TAB-apac': {
    type: 'TAB',
    children: [],
    parents: ['ROOT_ID', 'TABS-root', 'TAB-second', 'TABS-nested'],
    meta: { text: 'APAC', urlName: 'asia-pacific' },
  },
  'CHART-1': {
    type: 'CHART',
    parents: ['ROOT_ID', 'TABS-root', 'TAB-first'],
  },
};

const setup = (initial: Partial<TabsState> = {}, enabled = true) => {
  let history!: ReturnType<typeof useHistory>;
  const store = configureStore({
    reducer: (
      state: {
        dashboardState: TabsState;
        dashboardLayout: { present: typeof layout };
      } = {
        dashboardState: { activeTabs: [], editMode: false, ...initial },
        dashboardLayout: { present: layout },
      },
      action: { type: string; payload?: Partial<TabsState> },
    ) =>
      action.type === 'SET'
        ? {
            ...state,
            dashboardState: { ...state.dashboardState, ...action.payload },
          }
        : state,
  });
  const wrapper = ({ children }: { children?: ReactNode }) => (
    <Provider store={store}>
      <BrowserRouter basename={applicationRoot()}>{children}</BrowserRouter>
    </Provider>
  );
  const TestComponent = () => {
    history = useHistory();
    useSyncActiveTabsToUrl(enabled);
    return null;
  };
  render(<TestComponent />, { wrapper });
  return {
    getHistory: () => history,
    navigate: (path: string) => act(() => history.push(path)),
    update: (payload: Partial<TabsState>) =>
      act(() => {
        store.dispatch({ type: 'SET', payload });
      }),
  };
};

beforeEach(() => {
  jest.mocked(applicationRoot).mockReturnValue('/superset');
  window.history.replaceState({}, '', '/superset/dashboard/7/');
});

test('parses the active_tabs param into entries', () => {
  expect(parseActiveTabsParam('TAB-a, second/emea,,')).toEqual([
    'TAB-a',
    'second/emea',
  ]);
  expect(parseActiveTabsParam(null)).toEqual([]);
});

test('writes the tabs on screen by URL name, nested tabs as a path', () => {
  setup({ activeTabs: ['TAB-apac', 'TAB-second'] });

  expect(window.location.search).toBe('?active_tabs=second/asia-pacific');
});

test('leaves out active tabs whose enclosing tab is not active', () => {
  setup({ activeTabs: ['TAB-first', 'TAB-emea'] });

  expect(window.location.search).toBe('?active_tabs=first');
});

test('rewrites a link that names the tabs by ID', () => {
  window.history.replaceState(
    {},
    '',
    '/superset/dashboard/7/?active_tabs=TAB-second%2CTAB-emea',
  );
  setup({ activeTabs: ['TAB-second', 'TAB-emea'] });

  expect(window.location.search).toBe('?active_tabs=second/emea');
});

test('follows the active tabs as they change and clears them', () => {
  const { update } = setup({ activeTabs: ['TAB-first'] });

  update({ activeTabs: ['TAB-second', 'TAB-emea'] });
  expect(window.location.search).toBe('?active_tabs=second/emea');

  update({ activeTabs: [] });
  expect(window.location.search).toBe('');
});

test('keeps the other params and the hash', () => {
  window.history.replaceState(
    {},
    '',
    '/superset/dashboard/7/?native_filters_key=abc#CHART-1',
  );
  setup({ activeTabs: ['TAB-first'] });

  expect(window.location.search).toBe(
    '?native_filters_key=abc&active_tabs=first',
  );
  expect(window.location.hash).toBe('#CHART-1');
});

test('does not touch the URL in edit mode or before hydration', () => {
  setup({ activeTabs: ['TAB-first'], editMode: true });
  expect(window.location.search).toBe('');

  setup({ activeTabs: ['TAB-first'] }, false);
  expect(window.location.search).toBe('');
});

test.each([
  '/explore/',
  '/dashboard/list/',
  '/dashboard/',
  '/dashboard/7/extra/',
  '/dashboard-other/7/',
])('does not touch the URL outside a dashboard detail route: %s', path => {
  window.history.replaceState({}, '', `/superset${path}?custom=keep`);
  setup({ activeTabs: ['TAB-first'] });

  expect(window.location.search).toBe('?custom=keep');
});

test.each([
  ['', '7'],
  ['/analytics', '7'],
  ['/superset', '7'],
  ['/analytics', 'my-dashboard'],
])(
  'syncs tabs under application root %s for dashboard %s',
  (appRoot, dashboardId) => {
    jest.mocked(applicationRoot).mockReturnValue(appRoot);
    window.history.replaceState({}, '', `${appRoot}/dashboard/${dashboardId}/`);
    const { update } = setup({ activeTabs: ['TAB-first'] });

    update({ activeTabs: ['TAB-second'] });

    expect(window.location.pathname).toBe(
      `${appRoot}/dashboard/${dashboardId}/`,
    );
    expect(window.location.search).toBe('?active_tabs=second');
  },
);

test('does not sync stale tabs after navigating away from a dashboard', () => {
  const { navigate, update } = setup({ activeTabs: ['TAB-first'] });

  navigate('/explore/?custom=keep');
  update({ activeTabs: ['TAB-second'] });

  expect(window.location.pathname).toBe('/superset/explore/');
  expect(window.location.search).toBe('?custom=keep');
});

test('drops a deep link hash once the tabs on its path are deselected', () => {
  window.history.replaceState({}, '', '/superset/dashboard/7/#TAB-first');
  const { update } = setup({ activeTabs: ['TAB-first'] });
  expect(window.location.hash).toBe('#TAB-first');

  update({ activeTabs: ['TAB-second'] });

  expect(window.location.search).toBe('?active_tabs=second');
  expect(window.location.hash).toBe('');
});

test('keeps a deep link hash while the tabs on its path stay selected', () => {
  window.history.replaceState({}, '', '/superset/dashboard/7/#CHART-1');
  setup({ activeTabs: ['TAB-first'] });

  expect(window.location.search).toBe('?active_tabs=first');
  expect(window.location.hash).toBe('#CHART-1');
});

test('drops a hash targeting a chart once its tab is deselected', () => {
  window.history.replaceState({}, '', '/superset/dashboard/7/#CHART-1');
  const { update } = setup({ activeTabs: ['TAB-first'] });
  expect(window.location.hash).toBe('#CHART-1');

  update({ activeTabs: ['TAB-second'] });

  expect(window.location.search).toBe('?active_tabs=second');
  expect(window.location.hash).toBe('');
});

test('keeps syncing on the address bar path after a navigation made outside the router', () => {
  const { update } = setup({ activeTabs: ['TAB-first'] });
  window.history.replaceState({}, '', '/superset/dashboard/new-slug/');

  update({ activeTabs: ['TAB-second'] });
  expect(window.location.pathname).toBe('/superset/dashboard/new-slug/');
  expect(window.location.search).toBe('?active_tabs=second');

  update({ activeTabs: ['TAB-first'] });
  expect(window.location.pathname).toBe('/superset/dashboard/new-slug/');
  expect(window.location.search).toBe('?active_tabs=first');
});

test('keeps a deep link hash while hydration has yet to reconcile its tab', () => {
  window.history.replaceState({}, '', '/superset/dashboard/7/#CHART-1');
  const { update } = setup({ activeTabs: ['TAB-second'] });

  expect(window.location.search).toBe('?active_tabs=second');
  expect(window.location.hash).toBe('#CHART-1');

  update({ activeTabs: ['TAB-first'] });
  expect(window.location.hash).toBe('#CHART-1');

  update({ activeTabs: ['TAB-second'] });
  expect(window.location.hash).toBe('');
});

test('syncs tabs through the router on a dashboard with a non-ASCII slug', () => {
  window.history.replaceState({}, '', '/superset/dashboard/café/');
  const { getHistory, update } = setup({ activeTabs: ['TAB-first'] });

  update({ activeTabs: ['TAB-second'] });

  expect(window.location.search).toBe('?active_tabs=second');
  expect(getHistory().location.search).toBe('?active_tabs=second');
});

test('restores active_tabs after a save that drops the query without changing the slug', () => {
  window.history.replaceState(
    {},
    '',
    '/superset/dashboard/7/?active_tabs=second',
  );
  const { update } = setup({ activeTabs: ['TAB-second'], editMode: true });
  window.history.replaceState({}, '', '/superset/dashboard/7/');

  update({ editMode: false });

  expect(window.location.pathname).toBe('/superset/dashboard/7/');
  expect(window.location.search).toBe('?active_tabs=second');
});

test.each(['TAB-first', 'first'])(
  'preserves a changed hash over active_tabs=%s while syncing the selected tabs',
  activeTab => {
    window.history.replaceState(
      {},
      '',
      `/superset/dashboard/7/?active_tabs=${activeTab}`,
    );
    const { getHistory, update } = setup({ activeTabs: ['TAB-first'] });

    // Native hash navigation does not update React Router's location. The
    // dashboard's hash listener opens this path and Tabs publishes its selection.
    act(() => {
      window.location.hash = 'TAB-apac';
      window.dispatchEvent(new HashChangeEvent('hashchange'));
    });
    expect(getHistory().location.hash).toBe('');
    update({ activeTabs: ['TAB-second', 'TAB-apac'] });

    expect(window.location.search).toBe('?active_tabs=second/asia-pacific');
    expect(window.location.hash).toBe('#TAB-apac');

    // A later tab click must retire that hash rather than reopening its tab
    // on reload. Returning to the first tab also exercises the stale router.
    update({ activeTabs: ['TAB-first'] });
    expect(window.location.search).toBe('?active_tabs=first');
    expect(window.location.hash).toBe('');
  },
);

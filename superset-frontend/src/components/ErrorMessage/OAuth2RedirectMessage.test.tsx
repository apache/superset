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

import { Provider } from 'react-redux';
import { createStore, Store } from 'redux';
import { act, fireEvent, render, waitFor } from 'spec/helpers/testing-library';
import { ErrorLevel, ErrorSource, ErrorTypeEnum } from '@superset-ui/core';
import { reRunQuery } from 'src/SqlLab/actions/sqlLab';
import { triggerQuery } from 'src/components/Chart/chartAction';
import { onRefresh } from 'src/dashboard/actions/dashboardState';
import { UNSAVED_CHART_ID } from 'src/explore/constants';
import { api } from 'src/hooks/apiResources/queryApi';
import { useDashboardInfoStore } from 'src/dashboard/stores';
import type { DashboardInfo } from 'src/dashboard/types';
import { OAuth2RedirectMessage } from '.';

jest.mock('src/hooks/apiResources/queryApi', () => ({
  api: {
    util: {
      invalidateTags: jest
        .fn()
        .mockReturnValue({ type: 'mock/invalidateTags' }),
    },
    reducerPath: 'queryApi',
    reducer: (state = {}) => state,
    middleware:
      () => (next: (action: unknown) => unknown) => (action: unknown) =>
        next(action),
  },
}));

// Mock the Redux store
const mockStore = createStore(() => ({
  sqlLab: {
    queries: { 'query-id': { sql: 'SELECT * FROM table' } },
    queryEditors: [{ id: 'editor-id', latestQueryId: 'query-id' }],
    tabHistory: ['editor-id'],
  },
  explore: {
    slice: { slice_id: 123 },
  },
  charts: { '1': {}, '2': {} },
  dashboardInfo: { id: 'dashboard-id' },
}));

const mockStoreUnsavedChart = createStore(() => ({
  sqlLab: {
    queries: {},
    queryEditors: [],
    tabHistory: [],
  },
  explore: {
    slice: null,
  },
  charts: {},
  dashboardInfo: {},
}));

// Mock actions
jest.mock('src/SqlLab/actions/sqlLab', () => ({
  reRunQuery: jest.fn(),
}));

jest.mock('src/components/Chart/chartAction', () => ({
  triggerQuery: jest.fn(),
}));

jest.mock('src/dashboard/actions/dashboardState', () => ({
  onRefresh: jest.fn(),
}));

// Mock useDispatch; thunks run against the mock store. A module mock (rather
// than jest.spyOn) is needed because react-redux 8 exports are not
// reconfigurable, and useAppDispatch captures useDispatch when its module is
// first evaluated.
const mockDispatch = jest.fn((action: unknown): unknown =>
  typeof action === 'function'
    ? action(mockDispatch, mockStore.getState)
    : action,
);
const mockUseDispatch = jest.fn(() => mockDispatch);
jest.mock('react-redux', () => ({
  ...jest.requireActual('react-redux'),
  useDispatch: () => mockUseDispatch(),
}));

type OAuthMessage = { tabId?: string };

const globalWithBroadcastChannel = global as unknown as {
  BroadcastChannel: jest.Mock;
};

// Capture the channel instance created by the component so tests can drive its
// onmessage handler and assert it gets closed on unmount.
type MockChannel = {
  onmessage: ((event: { data: OAuthMessage }) => void) | null;
  close: jest.Mock;
};
let channels: MockChannel[];
const channelCloseMock = jest.fn();

beforeEach(() => {
  jest.useFakeTimers();
  jest.clearAllMocks();
  channels = [];
  globalWithBroadcastChannel.BroadcastChannel = jest
    .fn()
    .mockImplementation(() => {
      const channel: MockChannel = {
        onmessage: null,
        close: jest.fn(() => {
          channel.onmessage = null;
          channelCloseMock();
        }),
      };
      channels.push(channel);
      return channel;
    });
  useDashboardInfoStore.setState({
    dashboardInfo: { id: 'dashboard-id' } as unknown as DashboardInfo,
  });
});

function simulateBroadcastMessage(data: OAuthMessage) {
  channels.forEach(channel => channel.onmessage?.({ data }));
}

function simulateStorageMessage(data: OAuthMessage) {
  window.dispatchEvent(
    new StorageEvent('storage', {
      key: 'oauth2_auth_complete',
      newValue: JSON.stringify(data),
    }),
  );
}

const defaultProps = {
  error: {
    error_type: ErrorTypeEnum.OAUTH2_REDIRECT,
    message: "You don't have permission to access the data.",
    extra: {
      url: 'https://example.com',
      tab_id: 'tabId',
      redirect_uri: 'https://redirect.example.com',
    },
    level: 'warning' as ErrorLevel,
  },
  source: 'sqllab' as ErrorSource,
};

const setup = (overrides = {}, store: Store = mockStore) => (
  <Provider store={store}>
    <OAuth2RedirectMessage {...defaultProps} {...overrides} />;
  </Provider>
);

test('renders without crashing and displays the correct initial UI elements', () => {
  const { getByText } = render(setup());

  expect(getByText(/Authorization needed/i)).toBeInTheDocument();
  expect(getByText(/provide authorization/i)).toBeInTheDocument();
});

test('renders the prose body without preformatted/monospace styling so it wraps within the popover', () => {
  const { container } = render(setup());

  // The OAuth2 body is prose, not a stack trace, so it must not be styled as
  // preformatted (monospace + pre-wrap). Otherwise it renders as a single
  // unwrapped line that balloons the SQL Lab popover width.
  const description = container.querySelector('[data-testid="description"]');
  expect(description).not.toBeNull();
  expect(description).not.toHaveStyle({ whiteSpace: 'pre-wrap' });
});

test('renders the authorization link pointing at the OAuth2 URL', () => {
  const { getByText } = render(setup());

  const linkElement = getByText(/provide authorization/i).closest('a');
  expect(linkElement).toHaveAttribute('href', 'https://example.com');
  expect(linkElement).toHaveAttribute('target', '_blank');
});

test('closes the BroadcastChannel on unmount', () => {
  const { unmount } = render(setup());

  expect(globalWithBroadcastChannel.BroadcastChannel).toHaveBeenCalledWith(
    'oauth',
  );
  unmount();
  expect(channelCloseMock).toHaveBeenCalled();
});

test('dispatches reRunQuery action when a message with correct tab ID is received for SQL Lab', async () => {
  render(setup());

  simulateBroadcastMessage({ tabId: 'tabId' });
  simulateStorageMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(reRunQuery).toHaveBeenCalledWith({ sql: 'SELECT * FROM table' });
  });
  expect(reRunQuery).toHaveBeenCalledTimes(1);
});

test('dispatches reRunQuery action when storage event has matching tab ID', async () => {
  render(setup());

  simulateStorageMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(reRunQuery).toHaveBeenCalledWith({ sql: 'SELECT * FROM table' });
  });
});

test('waits for the SQL Lab query before consuming the completion', async () => {
  const initialState = {
    sqlLab: {
      queries: {},
      queryEditors: [{ id: 'editor-id', latestQueryId: 'query-id' }],
      tabHistory: ['editor-id'],
    },
    explore: { slice: null },
    charts: {},
    dashboardInfo: {},
  };
  const delayedQueryStore = createStore(
    (state: typeof initialState = initialState, action) =>
      action.type === 'load-query'
        ? {
            ...state,
            sqlLab: {
              ...state.sqlLab,
              queries: { 'query-id': { sql: 'SELECT * FROM table' } },
            },
          }
        : state,
  );
  render(setup({}, delayedQueryStore));

  simulateBroadcastMessage({ tabId: 'tabId' });
  expect(reRunQuery).not.toHaveBeenCalled();

  act(() => {
    delayedQueryStore.dispatch({ type: 'load-query' });
  });
  simulateStorageMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(reRunQuery).toHaveBeenCalledWith({ sql: 'SELECT * FROM table' });
  });
});

test('dispatches triggerQuery action for explore source upon receiving a correct message', async () => {
  render(setup({ source: 'explore' }));

  simulateBroadcastMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(triggerQuery).toHaveBeenCalledWith(true, 123);
  });
});

test('explore source with time range limits on: no triggerQuery until the check is valid', async () => {
  const limitsStore = createStore(() => ({
    ...mockStore.getState(),
    explore: {
      slice: { slice_id: 123 },
      controls: { slice_id: { value: 123 } },
      form_data: {},
      timeRangeLimits: {
        status: 'loaded',
        levels: [
          {
            source: 'global',
            policy: {
              max_span: { quantity: 30, time_grain: 'P1D' },
              max_look_back: null,
              max_look_forward: null,
            },
          },
        ],
        datasetId: 1,
      },
    },
  }));
  const limitsDispatch = jest.fn((action: unknown): unknown =>
    typeof action === 'function'
      ? action(limitsDispatch, limitsStore.getState)
      : action,
  );
  mockUseDispatch.mockReturnValue(limitsDispatch);
  (triggerQuery as jest.Mock).mockClear();
  render(setup({ source: 'explore' }, limitsStore));

  simulateBroadcastMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(limitsDispatch).toHaveBeenCalledWith({
      type: 'SET_TIME_RANGE_RUN_ON_VALID',
      run: 'mount',
    });
  });
  expect(triggerQuery).not.toHaveBeenCalled();
  mockUseDispatch.mockReturnValue(mockDispatch);
});

test('dispatches onRefresh action for dashboard source upon receiving a correct message', async () => {
  render(setup({ source: 'dashboard' }));

  simulateBroadcastMessage({ tabId: 'tabId' });

  await waitFor(() => {
    // Chart IDs are converted to numbers by the component via chartList.map(Number)
    expect(onRefresh).toHaveBeenCalledWith([1, 2], true, 0, 'dashboard-id');
  });
});

test('ignores messages with a mismatched tab ID', () => {
  render(setup());

  simulateBroadcastMessage({ tabId: 'someOtherTab' });

  expect(reRunQuery).not.toHaveBeenCalled();
});

test('dispatches triggerQuery with UNSAVED_CHART_ID for explore source when no saved chart exists', async () => {
  render(setup({ source: 'explore' as ErrorSource }, mockStoreUnsavedChart));

  simulateBroadcastMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(triggerQuery).toHaveBeenCalledWith(true, UNSAVED_CHART_ID);
  });
});

test('dispatches invalidateTags for Schemas when source is crud', async () => {
  render(setup({ source: 'crud' as ErrorSource }));

  simulateBroadcastMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(api.util.invalidateTags).toHaveBeenCalledWith([
      { type: 'Schemas', id: 'LIST' },
      { type: 'Catalogs', id: 'LIST' },
      'Tables',
      'TableMetadatas',
    ]);
  });
});

test('runs scoped mitigation once instead of CRUD invalidation', async () => {
  const errorMitigationFunction = jest.fn();
  render(
    setup({
      source: 'crud' as ErrorSource,
      errorMitigationFunction,
    }),
  );

  simulateBroadcastMessage({ tabId: 'tabId' });
  simulateStorageMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(errorMitigationFunction).toHaveBeenCalledTimes(1);
  });
  expect(api.util.invalidateTags).not.toHaveBeenCalled();
});

test('dispatches only once when both BroadcastChannel and storage signals arrive', async () => {
  render(setup());

  simulateBroadcastMessage({ tabId: 'tabId' });
  simulateStorageMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(reRunQuery).toHaveBeenCalledTimes(1);
  });
});

test('falls back to storage events when BroadcastChannel construction throws', async () => {
  globalWithBroadcastChannel.BroadcastChannel = jest
    .fn()
    .mockImplementation(() => {
      throw new Error('blocked');
    });

  render(setup());

  simulateStorageMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(reRunQuery).toHaveBeenCalledWith({ sql: 'SELECT * FROM table' });
  });
});

test('re-processes a later signal when the first arrived before state was ready', async () => {
  const initialState = {
    sqlLab: {
      queries: {},
      queryEditors: [{ id: 'editor-id' }],
      tabHistory: ['editor-id'],
    },
    explore: { slice: { slice_id: 123 } },
    charts: { '1': {}, '2': {} },
    dashboardInfo: { id: 'dashboard-id' },
  };
  type DynamicStoreState = typeof initialState;
  type DynamicStoreAction = { type: string };
  const dynamicStore = createStore(
    (state: DynamicStoreState = initialState, action: DynamicStoreAction) => {
      if (action.type === 'SET_READY') {
        return {
          ...state,
          sqlLab: {
            ...state.sqlLab,
            queries: { 'query-id': { sql: 'SELECT * FROM table' } },
            queryEditors: [{ id: 'editor-id', latestQueryId: 'query-id' }],
          },
        };
      }
      return state;
    },
  );

  const addEventListenerSpy = jest.spyOn(window, 'addEventListener');

  render(
    <Provider store={dynamicStore}>
      <OAuth2RedirectMessage {...defaultProps} />
    </Provider>,
  );

  const storageListenerCalls = () =>
    addEventListenerSpy.mock.calls.filter(([type]) => type === 'storage')
      .length;

  // First signal arrives before the SQL Lab query state is populated;
  // nothing dispatches and `handled` must NOT be flipped.
  simulateBroadcastMessage({ tabId: 'tabId' });
  expect(reRunQuery).not.toHaveBeenCalled();
  expect(globalWithBroadcastChannel.BroadcastChannel).toHaveBeenCalledTimes(1);
  expect(storageListenerCalls()).toBe(1);

  // Query state becomes available, then the storage fallback signal fires.
  act(() => {
    dynamicStore.dispatch({ type: 'SET_READY' });
  });

  // This unrelated
  // Redux update must not tear down and recreate the channel or its
  // storage listener: a regression that restores the old (state-dependent)
  // deps would still happen to pass this test's final assertion otherwise,
  // since the mock always hands back the same captured channel either way.
  expect(globalWithBroadcastChannel.BroadcastChannel).toHaveBeenCalledTimes(1);
  expect(channelCloseMock).not.toHaveBeenCalled();
  expect(storageListenerCalls()).toBe(1);

  simulateStorageMessage({ tabId: 'tabId' });

  await waitFor(() => {
    expect(reRunQuery).toHaveBeenCalledWith({ sql: 'SELECT * FROM table' });
  });

  addEventListenerSpy.mockRestore();
});

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    get: () => state,
  });
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'));
  });
}

function followAuthorizationLink(getByText: (text: RegExp) => HTMLElement) {
  const link = getByText(/provide authorization/i).closest('a');
  // jsdom doesn't open new tabs; stop the default so it doesn't try to navigate.
  link?.addEventListener('click', event => event.preventDefault(), {
    once: true,
  });
  fireEvent.click(link!);
}

// The default fixture's redirect URI (https://redirect.example.com) is on a
// different origin than the page (jsdom's http://localhost), so the OAuth2
// tab's BroadcastChannel/storage signals can never reach this tab.
afterEach(() => {
  jest.runOnlyPendingTimers();
  jest.useRealTimers();
  // Drop the own-property override so the jsdom getter applies again.
  delete (document as unknown as { visibilityState?: string }).visibilityState;
});

test('refreshes the dashboard when the user returns from the authorization tab', async () => {
  const { getByText } = render(setup({ source: 'dashboard' }));

  followAuthorizationLink(getByText);
  setVisibility('hidden');
  expect(onRefresh).not.toHaveBeenCalled();
  setVisibility('visible');
  act(() => {
    window.dispatchEvent(new Event('focus'));
  });

  await waitFor(() => {
    expect(onRefresh).toHaveBeenCalledWith([1, 2], true, 0, 'dashboard-id');
  });
  expect(onRefresh).toHaveBeenCalledTimes(1);
});

test('re-runs the chart when the user returns from a separate authorization window', async () => {
  const { getByText } = render(setup({ source: 'explore' }));

  followAuthorizationLink(getByText);
  act(() => {
    window.dispatchEvent(new Event('blur'));
  });
  act(() => {
    window.dispatchEvent(new Event('focus'));
  });

  await waitFor(() => {
    expect(triggerQuery).toHaveBeenCalledWith(true, 123);
  });
});

test('does not re-run on tab switches without following the authorization link', () => {
  render(setup({ source: 'dashboard' }));

  setVisibility('hidden');
  setVisibility('visible');
  act(() => {
    window.dispatchEvent(new Event('blur'));
    window.dispatchEvent(new Event('focus'));
  });

  expect(onRefresh).not.toHaveBeenCalled();
});

test('does not re-run before the user has left the tab', () => {
  const { getByText } = render(setup({ source: 'dashboard' }));

  followAuthorizationLink(getByText);
  act(() => {
    window.dispatchEvent(new Event('focus'));
  });

  expect(onRefresh).not.toHaveBeenCalled();
});

test('does not refresh twice when the completion signal also arrives', async () => {
  const { getByText } = render(setup({ source: 'dashboard' }));

  followAuthorizationLink(getByText);
  setVisibility('hidden');
  simulateBroadcastMessage({ tabId: 'tabId' });
  setVisibility('visible');

  await waitFor(() => {
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });
});

test.each(['sqllab', 'explore', 'dashboard', 'crud'] as const)(
  'does not repeat a successful speculative retry on completion for %s',
  source => {
    const { getByText } = render(setup({ source }));

    followAuthorizationLink(getByText);
    setVisibility('hidden');
    setVisibility('visible');

    const action = {
      sqllab: reRunQuery,
      explore: triggerQuery,
      dashboard: onRefresh,
      crud: api.util.invalidateTags,
    }[source];
    expect(action).toHaveBeenCalledTimes(1);

    simulateBroadcastMessage({ tabId: 'tabId' });
    simulateStorageMessage({ tabId: 'tabId' });
    expect(action).toHaveBeenCalledTimes(1);
  },
);

test('does not repeat successful scoped mitigation on completion', () => {
  const errorMitigationFunction = jest.fn();
  const { getByText } = render(
    setup({ source: 'crud', errorMitigationFunction }),
  );

  followAuthorizationLink(getByText);
  setVisibility('hidden');
  setVisibility('visible');
  expect(errorMitigationFunction).toHaveBeenCalledTimes(1);

  simulateStorageMessage({ tabId: 'tabId' });
  expect(errorMitigationFunction).toHaveBeenCalledTimes(1);
  expect(api.util.invalidateTags).not.toHaveBeenCalled();
});

test('keeps waiting for the same-origin signal when the callback is on this origin', () => {
  const { getByText } = render(
    setup({
      source: 'dashboard',
      error: {
        ...defaultProps.error,
        extra: {
          ...defaultProps.error.extra,
          redirect_uri: `${window.location.origin}/api/v1/database/oauth2/`,
        },
      },
    }),
  );

  followAuthorizationLink(getByText);
  setVisibility('hidden');
  setVisibility('visible');

  expect(onRefresh).not.toHaveBeenCalled();

  simulateBroadcastMessage({ tabId: 'tabId' });
  expect(onRefresh).toHaveBeenCalledTimes(1);
});

test.each(['broadcast', 'storage'] as const)(
  'retries the original %s completion after a new OAuth2 error ID',
  channel => {
    const retry = jest.fn();
    const { getByText, rerender } = render(
      setup({ source: 'crud', errorMitigationFunction: retry }),
    );
    followAuthorizationLink(getByText);
    setVisibility('hidden');
    setVisibility('visible');
    expect(retry).toHaveBeenCalledTimes(1);
    rerender(
      setup({
        source: 'crud',
        errorMitigationFunction: retry,
        error: {
          ...defaultProps.error,
          extra: { ...defaultProps.error.extra, tab_id: 'new-tab-id' },
        },
      }),
    );
    retry.mockClear();
    const complete =
      channel === 'broadcast'
        ? simulateBroadcastMessage
        : simulateStorageMessage;
    complete({ tabId: 'tabId' });
    expect(retry).toHaveBeenCalledTimes(1);
    simulateBroadcastMessage({ tabId: 'tabId' });
    simulateStorageMessage({ tabId: 'tabId' });
    expect(retry).toHaveBeenCalledTimes(1);
  },
);

test.each(['broadcast', 'storage'] as const)(
  'retains the original %s completion across the retry loading unmount',
  channel => {
    const retry = jest.fn();
    const { getByText, unmount } = render(
      setup({ source: 'crud', errorMitigationFunction: retry }),
    );
    followAuthorizationLink(getByText);
    setVisibility('hidden');
    setVisibility('visible');
    expect(retry).toHaveBeenCalledTimes(1);
    unmount();
    retry.mockClear();
    const complete =
      channel === 'broadcast'
        ? simulateBroadcastMessage
        : simulateStorageMessage;
    complete({ tabId: 'tabId' });
    render(
      setup({
        source: 'crud',
        errorMitigationFunction: retry,
        error: {
          ...defaultProps.error,
          extra: { ...defaultProps.error.extra, tab_id: 'new-tab-id' },
        },
      }),
    );
    expect(retry).toHaveBeenCalledTimes(1);
  },
);

test('retries a predecessor completion after the replacement prompt remounts', () => {
  const retry = jest.fn();
  const props = {
    source: 'crud',
    oauth2RetryKey: 'operation-a',
    errorMitigationFunction: retry,
  };
  const first = render(setup(props));
  followAuthorizationLink(first.getByText);
  setVisibility('hidden');
  setVisibility('visible');
  first.unmount();
  retry.mockClear();
  const nextProps = {
    ...props,
    error: {
      ...defaultProps.error,
      extra: { ...defaultProps.error.extra, tab_id: 'replacement-id' },
    },
  };
  render(setup(nextProps));
  const unrelatedRetry = jest.fn();
  render(
    setup({
      ...nextProps,
      oauth2RetryKey: 'operation-b',
      errorMitigationFunction: unrelatedRetry,
    }),
  );
  simulateBroadcastMessage({ tabId: 'tabId' });
  simulateStorageMessage({ tabId: 'tabId' });
  expect(retry).toHaveBeenCalledTimes(1);
  expect(unrelatedRetry).not.toHaveBeenCalled();
});

test('expires retained completion listeners after an abandoned speculative retry', () => {
  const first = render(setup({ source: 'dashboard' }));
  followAuthorizationLink(first.getByText);
  setVisibility('hidden');
  setVisibility('visible');
  first.unmount();
  jest.mocked(onRefresh).mockClear();
  act(() => {
    jest.advanceTimersByTime(5 * 60 * 1000);
  });
  render(
    setup({
      source: 'dashboard',
      error: {
        ...defaultProps.error,
        extra: { ...defaultProps.error.extra, tab_id: 'replacement-id' },
      },
    }),
  );
  simulateBroadcastMessage({ tabId: 'tabId' });
  simulateStorageMessage({ tabId: 'tabId' });
  expect(onRefresh).not.toHaveBeenCalled();
});

test.each(['sqllab', 'explore', 'dashboard', 'crud'] as const)(
  'retries a new %s error after loading and the original completion',
  source => {
    const action = {
      sqllab: reRunQuery,
      explore: triggerQuery,
      dashboard: onRefresh,
      crud: api.util.invalidateTags,
    }[source];
    const first = render(setup({ source }));
    followAuthorizationLink(first.getByText);
    setVisibility('hidden');
    setVisibility('visible');
    expect(action).toHaveBeenCalledTimes(1);
    first.unmount();
    simulateStorageMessage({ tabId: 'tabId' });
    render(
      setup({
        source,
        error: {
          ...defaultProps.error,
          extra: { ...defaultProps.error.extra, tab_id: 'replacement-id' },
        },
      }),
    );
    expect(action).toHaveBeenCalledTimes(2);
    simulateBroadcastMessage({ tabId: 'tabId' });
    simulateStorageMessage({ tabId: 'replacement-id' });
    expect(action).toHaveBeenCalledTimes(2);
  },
);

test('stale disposal preserves the replacement retained retry for a shared key', () => {
  const props = (tabId: string, retry: () => void) => ({
    source: 'crud',
    oauth2RetryKey: 'shared-metadata',
    errorMitigationFunction: retry,
    error: {
      ...defaultProps.error,
      extra: { ...defaultProps.error.extra, tab_id: tabId },
    },
  });
  const firstRetry = jest.fn();
  const first = render(setup(props('first-flow', firstRetry)));
  followAuthorizationLink(first.getByText);
  setVisibility('hidden');
  setVisibility('visible');
  first.rerender(setup(props('first-replacement', firstRetry)));

  const secondRetry = jest.fn();
  const second = render(setup(props('second-flow', secondRetry)));
  const links = second.getAllByText(/provide authorization/i);
  followAuthorizationLink(() => links[links.length - 1]);
  setVisibility('hidden');
  setVisibility('visible');
  expect(secondRetry).toHaveBeenCalledTimes(1);

  // The first prompt still holds the entry replaced by the second prompt.
  simulateStorageMessage({ tabId: 'first-replacement' });
  expect(firstRetry).toHaveBeenCalledTimes(2);
  first.unmount();
  second.unmount();
  secondRetry.mockClear();
  simulateStorageMessage({ tabId: 'second-flow' });
  render(setup(props('second-replacement', secondRetry)));
  expect(secondRetry).toHaveBeenCalledTimes(1);
});

test('confirmed retry disarms refocus after the OAuth2 flow ID changes', () => {
  const retry = jest.fn();
  const props = { source: 'crud', errorMitigationFunction: retry };
  const { getByText, rerender } = render(setup(props));
  followAuthorizationLink(getByText);
  setVisibility('hidden');
  simulateStorageMessage({ tabId: 'tabId' });
  expect(retry).toHaveBeenCalledTimes(1);
  rerender(
    setup({
      ...props,
      error: {
        ...defaultProps.error,
        extra: { ...defaultProps.error.extra, tab_id: 'confirmed-replacement' },
      },
    }),
  );
  setVisibility('visible');
  act(() => {
    window.dispatchEvent(new Event('blur'));
    window.dispatchEvent(new Event('focus'));
  });
  expect(retry).toHaveBeenCalledTimes(1);
});

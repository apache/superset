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
import {
  act,
  render,
  waitFor,
  createStore,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import { FeatureFlag, isFeatureEnabled } from '@superset-ui/core';
import fetchMock from 'fetch-mock';
import { ToastType } from 'src/components/MessageToasts/types';
import ExtensionsStartup from './ExtensionsStartup';
import ExtensionsLoader from './ExtensionsLoader';
import { chat } from 'src/core';
import getBootstrapData from 'src/utils/getBootstrapData';

jest.mock('src/utils/getBootstrapData', () => ({
  ...jest.requireActual('src/utils/getBootstrapData'),
  __esModule: true,
  default: jest.fn(() => ({ common: { conf: {} } })),
}));

// Mock the isFeatureEnabled function
jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const mockIsFeatureEnabled = isFeatureEnabled as jest.MockedFunction<
  typeof isFeatureEnabled
>;

const mockInitialState = {
  user: { userId: 1 },
};

const mockInitialStateNoUser = {
  user: { userId: undefined },
};

// Several tests below swap this out for a jest mock; restoring it in
// afterEach (rather than at the end of each test) means a failed
// assertion can never leave the prototype mocked for later tests.
const originalInitializeExtensions =
  ExtensionsLoader.prototype.initializeExtensions;

// Shared by the toast-assertion tests below so the store's message-toast
// shape and text-matching logic only need to be kept in sync in one place.
const getToasts = (
  store: ReturnType<typeof createStore>,
): { text: string; toastType: ToastType }[] => {
  const { messageToasts } = store.getState() as unknown as {
    messageToasts: { text: string; toastType: ToastType }[];
  };
  return messageToasts;
};

const getToastTexts = (store: ReturnType<typeof createStore>): string[] =>
  getToasts(store).map(({ text }) => text);

// Clean up global state before each test
beforeEach(() => {
  // Clear the window.superset object
  delete (window as any).superset;

  // Clear any existing ExtensionsLoader instance
  (ExtensionsLoader as any).instance = undefined;

  // Reset feature flag mock to enabled by default
  mockIsFeatureEnabled.mockReset();
  mockIsFeatureEnabled.mockReturnValue(true);

  // Setup fetch mocks for API calls
  fetchMock.clearHistory().removeRoutes();
  fetchMock.get('glob:*/api/v1/extensions/', {
    result: [],
  });
});

afterEach(() => {
  // Clean up after each test
  delete (window as any).superset;
  (ExtensionsLoader as any).instance = undefined;
  ExtensionsLoader.prototype.initializeExtensions =
    originalInitializeExtensions;

  // Reset mocks
  mockIsFeatureEnabled.mockReset();
  fetchMock.clearHistory().removeRoutes();
});

test('renders without crashing', () => {
  render(<ExtensionsStartup />, {
    useRedux: true,
    useRouter: true,
    initialState: mockInitialState,
  });

  // Component renders null initially (before extensions are loaded)
  expect(true).toBe(true);
});

test('sets up global superset object when user is logged in', async () => {
  // Mock initializeExtensions to avoid API calls in this test
  const loader = ExtensionsLoader.getInstance();
  const initializeSpy = jest
    .spyOn(loader, 'initializeExtensions')
    .mockImplementation(() => Promise.resolve([]));

  render(<ExtensionsStartup />, {
    useRedux: true,
    useRouter: true,
    initialState: mockInitialState,
  });

  await waitFor(() => {
    // Verify the global superset object is set up
    expect((window as any).superset).toBeDefined();
    expect((window as any).superset.authentication).toBeDefined();
    expect((window as any).superset.chat).toBeDefined();
    expect((window as any).superset.core).toBeDefined();
    expect((window as any).superset.commands).toBeDefined();
    expect((window as any).superset.extensions).toBeDefined();
    expect((window as any).superset.menus).toBeDefined();
    expect((window as any).superset.views).toBeDefined();
    expect((window as any).superset.sqlLab).toBeDefined();
    // Checked by shape rather than with `toBeDefined`, because the spread of
    // `@apache-superset/core` above these would satisfy that on its own: the
    // package is `export declare` stubs, which compile to no runtime code, so
    // a namespace left off the host list is still defined and every call on
    // it throws.
    expect(typeof (window as any).superset.dashboard.hasUnsavedChanges).toBe(
      'function',
    );
    expect(
      typeof (window as any).superset.dashboard.onDidChangeUnsavedChanges,
    ).toBe('function');
    expect(typeof (window as any).superset.dashboard.save).toBe('function');
    expect(typeof (window as any).superset.deferredWrites.read).toBe(
      'function',
    );
    expect(typeof (window as any).superset.deferredWrites.registerOracle).toBe(
      'function',
    );
    expect(
      typeof (window as any).superset.theme.getCategoricalSchemeNames,
    ).toBe('function');
    expect(typeof (window as any).superset.theme.getCategoricalSchemes).toBe(
      'function',
    );
    expect(typeof (window as any).superset.theme.getSchemeColors).toBe(
      'function',
    );
  });

  initializeSpy.mockRestore();
});

test('does not set up global superset object when user is not logged in', async () => {
  render(<ExtensionsStartup />, {
    useRedux: true,
    useRouter: true,
    initialState: mockInitialStateNoUser,
  });

  // Wait for the useEffect to complete and verify the global object is not set up
  await waitFor(() => {
    expect((window as any).superset).toBeUndefined();
  });
});

test('initializes ExtensionsLoader when user is logged in', async () => {
  // Mock initializeExtensions to avoid API calls, but track that it was called
  const loader = ExtensionsLoader.getInstance();
  const initializeSpy = jest
    .spyOn(loader, 'initializeExtensions')
    .mockImplementation(() => Promise.resolve([]));

  render(<ExtensionsStartup />, {
    useRedux: true,
    useRouter: true,
    initialState: mockInitialState,
  });

  await waitFor(() => {
    // Verify ExtensionsLoader initialization was called
    expect(initializeSpy).toHaveBeenCalledTimes(1);
    // The loader should exist and be ready to use
    expect(loader).toBeDefined();
    expect(loader.getExtensions).toBeDefined();
  });

  initializeSpy.mockRestore();
});

test('does not initialize ExtensionsLoader when user is not logged in', async () => {
  render(<ExtensionsStartup />, {
    useRedux: true,
    useRouter: true,
    initialState: mockInitialStateNoUser,
  });

  // Wait for the useEffect to complete and verify no initialization happened
  await waitFor(() => {
    const loader = ExtensionsLoader.getInstance();
    expect(loader).toBeDefined();
    // Since no initialization happened, there should be no extensions loaded initially
    expect(loader.getExtensions()).toEqual([]);
  });
});

test('only initializes once even with multiple renders', async () => {
  // Track calls to the loader's public API
  const loader = ExtensionsLoader.getInstance();
  const originalInitialize = loader.initializeExtensions;
  let initializeCallCount = 0;

  loader.initializeExtensions = jest.fn().mockImplementation(() => {
    initializeCallCount += 1;
    return Promise.resolve([]);
  });

  const { rerender } = render(<ExtensionsStartup />, {
    useRedux: true,
    useRouter: true,
    initialState: mockInitialState,
  });

  await waitFor(() => {
    expect(initializeCallCount).toBe(1);
  });

  // Re-render the component
  rerender(<ExtensionsStartup />);

  // Wait for any potential async operations, but expect no additional calls
  await waitFor(() => {
    expect(initializeCallCount).toBe(1);
  });

  // Verify initialization is still only called once
  expect(initializeCallCount).toBe(1);

  // Restore original method
  loader.initializeExtensions = originalInitialize;
});

test('initializes ExtensionsLoader when EnableExtensions feature flag is enabled', async () => {
  // Ensure feature flag is enabled
  mockIsFeatureEnabled.mockImplementation(
    (flag: FeatureFlag) => flag === FeatureFlag.EnableExtensions,
  );

  // Mock the initializeExtensions method to succeed
  ExtensionsLoader.prototype.initializeExtensions = jest
    .fn()
    .mockImplementation(() => Promise.resolve([]));

  render(<ExtensionsStartup />, {
    useRedux: true,
    useRouter: true,
    initialState: mockInitialState,
  });

  await waitFor(() => {
    // Verify feature flag was checked
    expect(mockIsFeatureEnabled).toHaveBeenCalledWith(
      FeatureFlag.EnableExtensions,
    );
    // Verify initialization was called
    expect(
      ExtensionsLoader.prototype.initializeExtensions,
    ).toHaveBeenCalledTimes(1);
  });
});

test('does not initialize ExtensionsLoader when EnableExtensions feature flag is disabled', async () => {
  // Disable the feature flag
  mockIsFeatureEnabled.mockReturnValue(false);

  const loader = ExtensionsLoader.getInstance();
  const initializeSpy = jest
    .spyOn(loader, 'initializeExtensions')
    .mockImplementation();

  render(<ExtensionsStartup />, {
    useRedux: true,
    useRouter: true,
    initialState: mockInitialState,
  });

  await waitFor(() => {
    // Verify feature flag was checked
    expect(mockIsFeatureEnabled).toHaveBeenCalledWith(
      FeatureFlag.EnableExtensions,
    );
    // Verify the global superset object is still set up
    expect((window as any).superset).toBeDefined();
    // But extensions should not be initialized
    expect(initializeSpy).not.toHaveBeenCalled();
  });

  initializeSpy.mockRestore();
});

test('surfaces a warning toast naming the extensions that failed to initialize', async () => {
  mockIsFeatureEnabled.mockReturnValue(true);

  // A single extension's remote entry failing does not reject the aggregate;
  // the loader resolves with the names of the failed extensions instead.
  ExtensionsLoader.prototype.initializeExtensions = jest
    .fn()
    .mockResolvedValue(['Broken Extension']);

  const store = createStore(mockInitialState, reducerIndex);

  render(
    <ExtensionsStartup>
      <div data-testid="child" />
    </ExtensionsStartup>,
    { store, useRouter: true },
  );

  await waitFor(() => {
    const toast = getToasts(store).find(({ text }) =>
      /Some extensions failed to load: Broken Extension/.test(text),
    );
    expect(toast).toBeDefined();
    expect(toast?.toastType).toBe(ToastType.Warning);
  });
});

test('renders children and surfaces a warning toast when init fails', async () => {
  // Ensure feature flag is enabled
  mockIsFeatureEnabled.mockReturnValue(true);

  // Mock the initializeExtensions method to reject so the caller's .catch runs.
  ExtensionsLoader.prototype.initializeExtensions = jest
    .fn()
    .mockRejectedValue(new Error('boom'));

  const store = createStore(mockInitialState, reducerIndex);

  const { container } = render(
    <ExtensionsStartup>
      <div data-testid="child" />
    </ExtensionsStartup>,
    { store, useRouter: true },
  );

  await waitFor(() => {
    expect(mockIsFeatureEnabled).toHaveBeenCalledWith(
      FeatureFlag.EnableExtensions,
    );
    expect(
      container.querySelector('[data-testid="child"]'),
    ).toBeInTheDocument();
  });

  // The failure must reach the user as a warning toast rather than being
  // swallowed silently.
  await waitFor(() => {
    const toast = getToasts(store).find(({ text }) =>
      /Extensions failed to load/.test(text),
    );
    expect(toast).toBeDefined();
    expect(toast?.toastType).toBe(ToastType.Warning);
  });
});

test('surfaces the response detail when the extension list fetch rejects', async () => {
  mockIsFeatureEnabled.mockImplementation(
    (flag: FeatureFlag) => flag === FeatureFlag.EnableExtensions,
  );

  // A failed SupersetClient call rejects with a Response, whose String()
  // form is "[object Response]" and says nothing about what went wrong.
  ExtensionsLoader.prototype.initializeExtensions = jest.fn().mockRejectedValue(
    new Response(JSON.stringify({ message: 'Service unavailable' }), {
      status: 503,
      statusText: 'Service Unavailable',
      headers: { 'Content-Type': 'application/json' },
    }),
  );

  const store = createStore(mockInitialState, reducerIndex);

  render(
    <ExtensionsStartup>
      <div data-testid="child" />
    </ExtensionsStartup>,
    { store, useRouter: true },
  );

  await waitFor(() => {
    const toastText = getToastTexts(store).find(text =>
      /Extensions failed to load/.test(text),
    );
    expect(toastText).toContain('Service unavailable');
    expect(toastText).not.toContain('[object');
  });
});

test.each([403, 404])('skips the startup warning for HTTP %i', async status => {
  mockIsFeatureEnabled.mockReturnValue(true);
  const initialize = jest
    .fn()
    .mockRejectedValue(new Response(null, { status }));
  ExtensionsLoader.prototype.initializeExtensions = initialize;
  const store = createStore(mockInitialState, reducerIndex);

  await act(async () => {
    render(<ExtensionsStartup />, { store, useRouter: true });
  });

  expect(initialize).toHaveBeenCalled();
  expect(getToasts(store)).toHaveLength(0);
});

test('registers the built-in chat assistant as the default chat only when it is enabled', async () => {
  const { unmount } = render(<ExtensionsStartup />, {
    useRedux: true,
    useRouter: true,
    initialState: mockInitialState,
  });
  expect(chat.getChat()).toBeUndefined();
  unmount();

  (getBootstrapData as jest.Mock).mockReturnValue({
    common: { conf: { BUILTIN_CHAT_ASSISTANT_ENABLED: true } },
  });
  const enabled = render(<ExtensionsStartup />, {
    useRedux: true,
    useRouter: true,
    initialState: mockInitialState,
  });
  await waitFor(() =>
    expect(chat.getChat()?.id).toBe('superset.chat-assistant'),
  );

  // An installed chat extension takes over; disposing it restores the built-in.
  const extensionChat = chat.registerChat(
    { id: 'acme.chat', name: 'Acme' },
    () => null,
    () => null,
  );
  expect(chat.getChat()?.id).toBe('acme.chat');
  extensionChat.dispose();
  expect(chat.getChat()?.id).toBe('superset.chat-assistant');

  enabled.unmount();
  expect(chat.getChat()).toBeUndefined();
  (getBootstrapData as jest.Mock).mockReturnValue({ common: { conf: {} } });
});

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
import { type ReactNode, useEffect, useState } from 'react';
import { act, fireEvent, render, screen } from 'spec/helpers/testing-library';
import { chat } from 'src/core/chat';
import ChatProvider from 'src/core/chat/ChatProvider';
import { LOG_ACTIONS_SPA_NAVIGATION } from 'src/logger/LogUtils';
import { logEvent } from 'src/logger/actions';
import type { User } from 'src/types/bootstrapTypes';
import getBootstrapData from 'src/utils/getBootstrapData';
import App, { mainContentFocusCss, pageScrollShellCss } from './App';

jest.mock('src/setup/setupApp', () => jest.fn());
jest.mock('src/setup/setupPlugins', () => jest.fn());
jest.mock('src/setup/setupCodeOverrides', () => jest.fn());
jest.mock('@superset-ui/core/components/ThemedAgGridReact', () => ({
  setupAGGridModules: jest.fn(),
}));
jest.mock('src/features/home/Menu', () => () => null);
jest.mock('src/components/MessageToasts/ToastContainer', () => () => null);
jest.mock(
  'src/extensions/ExtensionsStartup',
  () =>
    ({ children }: { children: ReactNode }) =>
      children,
);
jest.mock('./RootContextProviders', () => ({
  RootContextProviders: ({ children }: { children: ReactNode }) => children,
}));
jest.mock('./routes', () => ({
  routes: [],
  isFrontendRoute: () => true,
}));
jest.mock('src/utils/getBootstrapData', () => {
  const original = jest.requireActual('src/utils/getBootstrapData');
  // Shared across calls so a test can make the user anonymous before rendering
  const user = { userId: 1, username: 'admin', isAnonymous: false };
  return {
    ...original,
    __esModule: true,
    default: () => ({
      ...original.default(),
      user,
    }),
  };
});
jest.mock('src/logger/actions', () => ({
  logEvent: jest.fn(() => ({ type: 'MOCK_LOG_EVENT' })),
}));

test('changing chat display mode preserves the mounted panel and in-flight state', () => {
  ChatProvider.getInstance().reset();
  window.featureFlags = { ENABLE_EXTENSIONS: true };
  const stream = new EventTarget();
  const mounted = jest.fn();
  const unmounted = jest.fn();
  const Panel = () => {
    const [draft, setDraft] = useState('');
    const [answer, setAnswer] = useState('');
    useEffect(() => {
      mounted();
      const receive = () => setAnswer(previous => `${previous}chunk `);
      stream.addEventListener('chunk', receive);
      return () => {
        unmounted();
        stream.removeEventListener('chunk', receive);
      };
    }, []);
    return (
      <>
        <input
          aria-label="Draft"
          value={draft}
          onChange={event => setDraft(event.target.value)}
        />
        <p data-test="streamed-answer">{answer}</p>
        <details>
          <summary>Tool result</summary>
          <pre>Rows: 3</pre>
        </details>
      </>
    );
  };
  const registration = chat.registerChat(
    { id: 'stateful.chat', name: 'Stateful chat' },
    () => <button type="button">Open chat</button>,
    Panel,
  );
  const { unmount } = render(<App />);
  act(() => chat.open());
  const input = screen.getByRole('textbox', { name: 'Draft' });
  const answer = screen.getByTestId('streamed-answer');
  const details = screen.getByText('Tool result').closest('details');
  fireEvent.change(input, { target: { value: 'Unsent question' } });
  fireEvent.click(screen.getByText('Tool result'));
  act(() => stream.dispatchEvent(new Event('chunk')));

  for (const mode of ['panel', 'floating', 'panel', 'floating'] as const) {
    act(() => chat.setDisplayMode(mode));
    expect(screen.getByRole('textbox', { name: 'Draft' })).toBe(input);
    expect(input).toHaveValue('Unsent question');
    expect(screen.getByTestId('streamed-answer')).toBe(answer);
    expect(answer).toHaveTextContent('chunk');
    expect(details).toHaveAttribute('open');
    expect(mounted).toHaveBeenCalledTimes(1);
    expect(unmounted).not.toHaveBeenCalled();
  }
  act(() => stream.dispatchEvent(new Event('chunk')));
  expect(answer).toHaveTextContent('chunk chunk');
  act(() => chat.close());
  expect(unmounted).toHaveBeenCalledTimes(1);
  expect(
    screen.queryByRole('textbox', { name: 'Draft' }),
  ).not.toBeInTheDocument();
  unmount();
  registration.dispose();
  window.featureFlags = {};
});

test('logs spa_navigation for a logged-in user', () => {
  jest.mocked(logEvent).mockClear();
  const { unmount } = render(<App />);
  expect(logEvent).toHaveBeenCalledWith(LOG_ACTIONS_SPA_NAVIGATION, {
    path: window.location.pathname,
  });
  unmount();
});

// An anonymous beacon to /log/ from the login page can overwrite the session
// cookie that holds the OAuth state and fail the SSO login (superset#45587).
test('does not log spa_navigation for an anonymous user', () => {
  const user = getBootstrapData().user as User;
  user.isAnonymous = true;
  jest.mocked(logEvent).mockClear();
  try {
    const { unmount } = render(<App />);
    expect(logEvent).not.toHaveBeenCalled();
    unmount();
  } finally {
    user.isAnonymous = false;
  }
});

// WCAG 2.4.1 (Bypass Blocks): keyboard users need a link ahead of the
// navigation that moves focus straight to the page content.
test('renders a skip link before the content that focuses the main landmark', () => {
  const { unmount } = render(<App />);
  const skipLink = screen.getByRole('link', { name: 'Skip to main content' });
  const main = screen.getByRole('main');

  expect(main).toHaveAttribute('id', 'main-content');
  expect(skipLink).toHaveAttribute('href', '#main-content');
  expect(
    skipLink.compareDocumentPosition(main) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();

  fireEvent.click(skipLink);
  expect(main).toHaveFocus();
  unmount();
});

// Standalone pages render no navigation (Menu returns nothing), so a skip link
// there would be a first tab stop with nothing to skip.
test('does not render the skip link when the navigation is hidden in standalone mode', () => {
  const originalUrl = window.location.href;
  window.history.replaceState({}, '', '/dashboard/1/?standalone=1');
  try {
    const { unmount } = render(<App />);
    expect(screen.getByRole('main')).toBeInTheDocument();
    expect(
      screen.queryByRole('link', { name: 'Skip to main content' }),
    ).not.toBeInTheDocument();
    unmount();
  } finally {
    window.history.replaceState({}, '', originalUrl);
  }
});

// Programmatic focus on the main landmark should not flash an outline around
// the whole page content.
test('the main landmark hides the outline of its programmatic focus', () => {
  expect(mainContentFocusCss.styles).toMatch(/\[tabindex='-1'\]:focus/);
  expect(mainContentFocusCss.styles).toMatch(/outline:\s*none/);
});

// Locks in the page-scroll shell's CSS contract (superset#44867). #app is a
// growable flex item, so the shell must take the height #app grants it. A 100vh
// shell overflows #app whenever a host page injects content above it, and
// Explore/SQL Lab hide body overflow, leaving that overflow unreachable.
test('the page-scroll shell fills #app instead of claiming a whole viewport', () => {
  expect(pageScrollShellCss.styles).toMatch(/flex:\s*1 1 auto/);
  expect(pageScrollShellCss.styles).toMatch(/min-height:\s*0/);
  expect(pageScrollShellCss.styles).not.toMatch(/min-height:\s*100vh/);
});

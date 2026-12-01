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
import { fireEvent, render, screen } from 'spec/helpers/testing-library';
import { chat } from 'src/core';
import ChatProvider from 'src/core/chat/ChatProvider';
import { LocalStorageKeys } from 'src/utils/localStorageHelpers';
import DraftBanner from './DraftBanner';

const PRIVATE = "You're editing. Only you can see changes until you save.";

beforeEach(() => {
  localStorage.clear();
  ChatProvider.getInstance().reset();
});

test('the banner says who can see the changes, and that MCP can make them', () => {
  render(<DraftBanner />);

  expect(
    screen.getByText(`${PRIVATE} You can also use MCP to make changes.`),
  ).toBeInTheDocument();
});

test('with a chat, the banner points to the assistant as well', () => {
  chat.registerChat(
    { id: 'acme.chat', name: 'Acme Chat' },
    () => null,
    () => null,
  );
  render(<DraftBanner />);

  expect(
    screen.getByText(
      `${PRIVATE} You can also ask the AI assistant or use MCP to make changes.`,
    ),
  ).toBeInTheDocument();
});

test('the banner is informational and holds no buttons', () => {
  const { container } = render(<DraftBanner />);

  expect(container.querySelector('.ant-alert-info')).not.toBeNull();
  expect(
    screen.queryAllByRole('button', { name: /save|discard|undo/i }),
  ).toEqual([]);
});

test('a closed banner stays closed for this user', () => {
  const { container, unmount } = render(<DraftBanner />);

  fireEvent.click(container.querySelector('.ant-alert-close-icon') as Element);

  expect(screen.queryByTestId('canvas-draft-banner')).not.toBeInTheDocument();
  expect(
    localStorage.getItem(LocalStorageKeys.CanvasEditBannerDismissed),
  ).not.toBeNull();
  unmount();
  render(<DraftBanner />);
  expect(screen.queryByTestId('canvas-draft-banner')).not.toBeInTheDocument();
});

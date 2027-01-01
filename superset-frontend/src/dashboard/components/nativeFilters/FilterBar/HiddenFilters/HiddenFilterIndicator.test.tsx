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
import { NativeFilterType } from '@superset-ui/core';
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import { HiddenFilterIndicator } from './HiddenFilterIndicator';

const filter = { id: 'f1', type: NativeFilterType.NativeFilter, hidden: true };

const renderIndicator = (stale?: string[]) =>
  render(<HiddenFilterIndicator filter={filter} />, {
    useRedux: true,
    initialState: {
      dashboardState: {
        hiddenFilterStaleDefaults: stale ? { f1: stale } : {},
      },
    },
  });

beforeEach(() => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
});

afterEach(() => {
  window.featureFlags = {};
});

test('shows only the Hidden tag when the default is valid', () => {
  renderIndicator();
  expect(screen.getByText('Hidden')).toBeInTheDocument();
  expect(screen.queryByTestId('hidden-filter-stale-default')).toBeNull();
});

test('shows a warning icon with the stale default tooltip', async () => {
  renderIndicator(['Oslo']);
  const icon = screen.getByRole('button', { name: 'Show info tooltip' });
  await userEvent.hover(icon);
  expect(
    await screen.findByRole('tooltip', {
      name: /The default value ‘Oslo’ is no longer in the data/,
    }),
  ).toBeInTheDocument();
});

test('the warning is a button the keyboard can reach, and it opens on focus', async () => {
  renderIndicator(['Oslo']);
  await userEvent.tab();
  await userEvent.tab();
  const button = screen.getByRole('button', { name: 'Show info tooltip' });
  expect(button).toHaveFocus();
  expect(button).toHaveAccessibleDescription(
    /The default value ‘Oslo’ is no longer in the data/,
  );
  expect(
    await screen.findByRole('tooltip', {
      name: /The default value ‘Oslo’ is no longer in the data/,
    }),
  ).toBeInTheDocument();
});

test('the Hidden tag can be focused and is described for screen readers', async () => {
  renderIndicator();
  await userEvent.tab();
  expect(screen.getByTestId('hidden-filter-indicator')).toHaveFocus();
  expect(
    screen.getByTestId('hidden-filter-indicator'),
  ).toHaveAccessibleDescription(
    'Hidden from viewers. It still applies to charts.',
  );
});

test('renders nothing with the flag off', () => {
  window.featureFlags = {};
  renderIndicator(['Oslo']);
  expect(screen.queryByText('Hidden')).toBeNull();
  expect(screen.queryByTestId('hidden-filter-stale-default')).toBeNull();
});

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
import type { ReactNode } from 'react';
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import { ThemeContext } from 'src/theme/ThemeProvider';
import type { ThemeContextType } from '@apache-superset/core/theme';
import ComponentThemeProvider from '.';

const providerProps: Array<{ withGlobalStyles?: boolean }> = [];

const fakeTheme = {
  SupersetThemeProvider: ({
    children,
    withGlobalStyles,
  }: {
    children: ReactNode;
    withGlobalStyles?: boolean;
  }) => {
    providerProps.push({ withGlobalStyles });
    return <div data-test="component-theme-scope">{children}</div>;
  },
};

const initialState = (themeId?: number) => ({
  dashboardLayout: {
    present: {
      'CHART-1': {
        id: 'CHART-1',
        type: 'CHART',
        children: [],
        parents: ['ROOT_ID'],
        meta: themeId === undefined ? {} : { themeId },
      },
    },
    past: [],
    future: [],
  },
});

const renderWithContext = (
  context: Partial<ThemeContextType>,
  themeId?: number,
) =>
  render(
    <ThemeContext.Provider value={context as ThemeContextType}>
      <ComponentThemeProvider layoutId="CHART-1">
        <span>chart body</span>
      </ComponentThemeProvider>
    </ThemeContext.Provider>,
    { useRedux: true, initialState: initialState(themeId) },
  );

beforeEach(() => {
  providerProps.length = 0;
});

test('renders children as a pass-through when no theme is assigned', () => {
  const createDashboardThemeProvider = jest.fn();
  renderWithContext({ createDashboardThemeProvider });
  expect(screen.getByText('chart body')).toBeInTheDocument();
  expect(createDashboardThemeProvider).not.toHaveBeenCalled();
});

test('applies the assigned theme as a scoped provider without global styles', async () => {
  const createDashboardThemeProvider = jest.fn().mockResolvedValue(fakeTheme);
  renderWithContext({ createDashboardThemeProvider }, 7);
  expect(await screen.findByTestId('component-theme-scope')).toHaveTextContent(
    'chart body',
  );
  expect(createDashboardThemeProvider).toHaveBeenCalledWith('7');
  expect(providerProps.at(-1)).toEqual({ withGlobalStyles: false });
});

test('falls back to the inherited theme when the theme cannot be loaded', async () => {
  const createDashboardThemeProvider = jest.fn().mockResolvedValue(null);
  renderWithContext({ createDashboardThemeProvider }, 7);
  await waitFor(() => expect(createDashboardThemeProvider).toHaveBeenCalled());
  expect(screen.getByText('chart body')).toBeInTheDocument();
  expect(screen.queryByTestId('component-theme-scope')).not.toBeInTheDocument();
});

test('skips component themes when an explicit theme config override is active', () => {
  const createDashboardThemeProvider = jest.fn().mockResolvedValue(fakeTheme);
  renderWithContext(
    { createDashboardThemeProvider, hasThemeConfigOverride: true },
    7,
  );
  expect(createDashboardThemeProvider).not.toHaveBeenCalled();
  expect(screen.getByText('chart body')).toBeInTheDocument();
});

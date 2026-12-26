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
import '@testing-library/jest-dom';
import { ReactNode, ReactElement } from 'react';
// eslint-disable-next-line no-restricted-imports
import {
  render,
  RenderOptions,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import {
  ThemeProvider,
  themeObject,
  supersetTheme,
} from '@apache-superset/core/theme';
import { SupersetThemeProvider } from 'src/theme/ThemeProvider';
import { ThemeController } from 'src/theme/ThemeController';
import { BrowserRouter } from 'react-router-dom';
import { Provider } from 'react-redux';
import { DndProvider } from 'react-dnd';
import { HTML5Backend } from 'react-dnd-html5-backend';
import { DndContext } from '@dnd-kit/core';
import reducerIndex from 'spec/helpers/reducerIndex';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import { configureStore, Store } from '@reduxjs/toolkit';
import { api } from 'src/hooks/apiResources/queryApi';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import userEvent from '@testing-library/user-event';

type Options = Omit<RenderOptions, 'queries'> & {
  useRedux?: boolean;
  useDnd?: boolean;
  useDndKit?: boolean; // Use @dnd-kit instead of react-dnd
  useQueryParams?: boolean;
  useRouter?: boolean;
  useTheme?: boolean;
  initialState?: {};
  reducers?: {};
  store?: Store;
};

const themeController = new ThemeController({ themeObject });

export const createStore = (initialState: object = {}, reducers: object = {}) =>
  configureStore({
    preloadedState: initialState,
    reducer: {
      ...reducers,
      [api.reducerPath]: api.reducer,
    },
    middleware: getDefaultMiddleware =>
      getDefaultMiddleware({
        // Chart query controllers are AbortControllers, mutable by design
        immutableCheck: { ignoredPaths: [/queryController/] },
      }).concat(api.middleware),
    devTools: false,
  });

export const defaultStore = createStore();

export function createWrapper(options?: Options) {
  const {
    useDnd,
    useDndKit,
    useRedux,
    useQueryParams,
    useRouter,
    useTheme,
    initialState,
    reducers,
    store,
  } = options || {};

  // One QueryClient per createWrapper call (i.e. per test), created here in the
  // closure so a wrapper re-render doesn't wipe the cache mid-test.
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });

  return ({ children }: { children?: ReactNode }) => {
    let result = (
      <ThemeProvider theme={supersetTheme}>
        <QueryClientProvider client={queryClient}>
          {children}
        </QueryClientProvider>
      </ThemeProvider>
    );

    if (useTheme) {
      result = (
        <SupersetThemeProvider themeController={themeController}>
          {result}
        </SupersetThemeProvider>
      );
    }

    if (useDndKit) {
      result = <DndContext>{result}</DndContext>;
    }

    if (useDnd) {
      // @ts-ignore react-dnd's DndProviderProps omits `children` under React 18 types
      result = <DndProvider backend={HTML5Backend}>{result}</DndProvider>;
    }

    if (useRedux || store) {
      const mockStore =
        store ?? createStore(initialState, reducers || reducerIndex);
      result = <Provider store={mockStore}>{result}</Provider>;
    }

    if (useQueryParams) {
      result = (
        <QueryParamProvider adapter={ReactRouter5Adapter}>
          {result}
        </QueryParamProvider>
      );
    }

    if (useRouter) {
      result = <BrowserRouter>{result}</BrowserRouter>;
    }

    return result;
  };
}

const customRender = (ui: ReactElement, options?: Options) =>
  render(ui, { wrapper: createWrapper(options), ...options });

export function sleep(time: number) {
  return new Promise(resolve => {
    setTimeout(resolve, time);
  });
}

export {
  act,
  cleanup,
  configure,
  createEvent,
  waitFor,
  fireEvent,
  getByText,
  screen,
  waitForElementToBeRemoved,
  within,
  type RenderResult,
} from '@testing-library/react';
export { customRender as render };
export { default as userEvent } from '@testing-library/user-event';

export async function selectOption(option: string, selectName?: string) {
  // Use findByRole (async) to wait for element to be ready, preventing race conditions on slow CI
  const select = await screen.findByRole(
    'combobox',
    selectName ? { name: selectName } : {},
  );
  await userEvent.click(select);
  const item = await waitFor(() =>
    within(
      // eslint-disable-next-line testing-library/no-node-access
      document.querySelector('.ant-select-dropdown-list')!,
    ).getByText(option),
  );
  await userEvent.click(item);
}

/**
 * Select an option from a compact pill filter (new UI that replaced comboboxes).
 * Clicks the pill button matching the label, then clicks the option in the panel.
 */
export async function selectPillOption(option: string, pillLabel?: string) {
  let pill: HTMLElement;
  if (pillLabel) {
    // Find the pill whose text content includes the label
    pill = await waitFor(() => {
      const pills = screen.getAllByTestId('compact-filter-pill');
      const match = pills.find(p => p.textContent?.includes(pillLabel));
      if (!match)
        throw new Error(`Could not find pill with label "${pillLabel}"`);
      return match;
    });
  } else {
    pill = await screen.findByTestId('compact-filter-pill');
  }
  await userEvent.click(pill);
  // Wait for the option list to appear and click the item
  const item = await waitFor(() => {
    const listbox = document.querySelector('[role="listbox"]');
    if (!listbox) throw new Error('No listbox found');
    const opt = within(listbox as HTMLElement).getByText(option);
    if (!opt) throw new Error(`Option "${option}" not found`);
    return opt;
  });
  await userEvent.click(item);
}

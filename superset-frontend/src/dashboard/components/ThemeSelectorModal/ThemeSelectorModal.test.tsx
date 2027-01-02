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
import fetchMock from 'fetch-mock';
import {
  createStore,
  render,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import { previewThemeStore } from 'src/dashboard/components/ComponentThemeProvider/previewThemeStore';
import type { RootState } from 'src/dashboard/types';
import ThemeSelectorModal from '.';

const layout = (rowThemeId?: number, chartThemeId?: number) => ({
  dashboardLayout: {
    present: {
      ROOT_ID: { id: 'ROOT_ID', type: 'ROOT', children: ['ROW-1'] },
      'ROW-1': {
        id: 'ROW-1',
        type: 'ROW',
        children: ['CHART-1'],
        parents: ['ROOT_ID'],
        meta: rowThemeId === undefined ? {} : { themeId: rowThemeId },
      },
      'CHART-1': {
        id: 'CHART-1',
        type: 'CHART',
        children: [],
        parents: ['ROOT_ID', 'ROW-1'],
        meta: chartThemeId === undefined ? {} : { themeId: chartThemeId },
      },
    },
    past: [],
    future: [],
  },
});

beforeEach(() => {
  fetchMock.get('glob:*/api/v1/theme/?q=*', {
    result: [
      { id: 7, theme_name: 'Row theme' },
      { id: 9, theme_name: 'Chart theme' },
    ],
  });
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  previewThemeStore.clear('CHART-1');
});

test('does not preselect or offer to clear an inherited theme', async () => {
  render(<ThemeSelectorModal layoutId="CHART-1" show onHide={jest.fn()} />, {
    useRedux: true,
    initialState: layout(7),
  });
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(/\/api\/v1\/theme\/\?q=/)).toHaveLength(
      1,
    ),
  );
  expect(screen.queryByText('Row theme')).not.toBeInTheDocument();
  expect(screen.queryByTestId('component-theme-clear')).not.toBeInTheDocument();
  expect(screen.getByTestId('component-theme-apply')).toBeDisabled();
});

test("preselects the component's own override and offers to clear it", async () => {
  render(<ThemeSelectorModal layoutId="CHART-1" show onHide={jest.fn()} />, {
    useRedux: true,
    initialState: layout(7, 9),
  });
  expect(await screen.findByText('Chart theme')).toBeInTheDocument();
  expect(screen.getByTestId('component-theme-clear')).toBeInTheDocument();
  expect(screen.getByTestId('component-theme-apply')).toBeEnabled();
});

test('clearing stores an explicit null override and closes', async () => {
  const onHide = jest.fn();
  const store = createStore(layout(7, 9), reducerIndex);
  render(<ThemeSelectorModal layoutId="CHART-1" show onHide={onHide} />, {
    store,
  });
  (await screen.findByTestId('component-theme-clear')).click();
  expect(onHide).toHaveBeenCalled();
  const state = store.getState() as unknown as RootState;
  expect(state.dashboardLayout.present['CHART-1'].meta.themeId).toBeNull();
});

test('registers a live preview while open and removes it on close', async () => {
  const { rerender } = render(
    <ThemeSelectorModal layoutId="CHART-1" show onHide={jest.fn()} />,
    { useRedux: true, initialState: layout(undefined, 9) },
  );
  await waitFor(() => expect(previewThemeStore.get('CHART-1')).toBe(9));
  rerender(
    <ThemeSelectorModal layoutId="CHART-1" show={false} onHide={jest.fn()} />,
  );
  await waitFor(() => expect(previewThemeStore.get('CHART-1')).toBeUndefined());
});

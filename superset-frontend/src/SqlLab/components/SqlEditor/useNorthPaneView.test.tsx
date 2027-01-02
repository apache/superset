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
import configureMockStore from 'redux-mock-store';
import thunk from 'redux-thunk';
import { act, renderHook } from '@testing-library/react';
import { createWrapper } from 'spec/helpers/testing-library';
import { QUERY_EDITOR_SET_NORTH_PANE_VIEW } from 'src/SqlLab/actions/sqlLab';
import type { QueryEditor } from 'src/SqlLab/types';
import useNorthPaneView from './useNorthPaneView';

const mockStore = configureMockStore([thunk]);

const storageKey = 'sqllab.northPaneView.qe-1';

const editor = (over: Partial<QueryEditor> = {}) =>
  ({
    id: 'qe-1',
    immutableId: 'immutable-1',
    name: 'tab',
    sql: '',
    remoteId: null,
    loaded: true,
    ...over,
  }) as QueryEditor;

const setup = (queryEditor: QueryEditor) => {
  const store = mockStore({});
  const hook = renderHook(
    ({ qe }: { qe: QueryEditor }) => useNorthPaneView(qe),
    {
      initialProps: { qe: queryEditor },
      wrapper: createWrapper({ useRedux: true, store }),
    },
  );
  const setViewActions = () =>
    store
      .getActions()
      .filter(action => action.type === QUERY_EDITOR_SET_NORTH_PANE_VIEW);
  return { ...hook, setViewActions };
};

afterEach(() => localStorage.clear());

test('follows a view that reaches the query editor after mount', () => {
  // A tab's state is fetched from the backend after its editor mounts, so
  // the saved view arrives on the query editor later than the first render.
  const { result, rerender } = setup(editor({ loaded: false }));
  expect(result.current.northPaneViewId).toBeNull();

  rerender({ qe: editor({ northPaneViewId: 'acme.notebook' }) });

  expect(result.current.northPaneViewId).toBe('acme.notebook');
  expect(localStorage.getItem(storageKey)).toBe('acme.notebook');
});

test('writes a view known only to this browser onto the query editor', () => {
  // Tabs opened before the view was saved with the tab state only have it in
  // localStorage; putting it on the editor gets it saved from here on.
  localStorage.setItem(storageKey, 'acme.notebook');
  const { result, setViewActions } = setup(editor());

  expect(result.current.northPaneViewId).toBe('acme.notebook');
  expect(setViewActions()).toEqual([
    expect.objectContaining({ northPaneViewId: 'acme.notebook' }),
  ]);
});

test('does not write onto a query editor that has not loaded yet', () => {
  localStorage.setItem(storageKey, 'acme.notebook');
  const { setViewActions } = setup(editor({ loaded: false }));

  expect(setViewActions()).toHaveLength(0);
});

test('does not write a view the query editor already carries', () => {
  const { setViewActions } = setup(
    editor({ northPaneViewId: 'acme.notebook' }),
  );

  expect(setViewActions()).toHaveLength(0);
});

test('keeps the query editor in step with a change from another window', () => {
  const { result, setViewActions } = setup(editor());

  act(() => {
    window.dispatchEvent(
      new StorageEvent('storage', {
        key: storageKey,
        newValue: 'acme.notebook',
      }),
    );
  });

  expect(result.current.northPaneViewId).toBe('acme.notebook');
  expect(setViewActions()).toEqual([
    expect.objectContaining({ northPaneViewId: 'acme.notebook' }),
  ]);
});

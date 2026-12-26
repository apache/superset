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
import type { ComponentProps } from 'react';
import type { DragEndEvent } from '@dnd-kit/core';
import {
  act,
  createStore,
  fireEvent,
  render,
  screen,
  waitFor,
  userEvent,
} from 'spec/helpers/testing-library';
import fetchMock from 'fetch-mock';
import TabbedSqlEditors from 'src/SqlLab/components/TabbedSqlEditors';
import { extraQueryEditor1, initialState } from 'src/SqlLab/fixtures';
import { newQueryTabName } from 'src/SqlLab/utils/newQueryTabName';
import { Store } from 'redux';
import { RootState } from 'src/views/store';
import { QueryEditor } from 'src/SqlLab/types';
import { commands, menus } from 'src/core';
import { ViewLocations } from 'src/core/viewLocations';
import ExtensionsLoader from 'src/extensions/ExtensionsLoader';
import { SupersetClient } from '@superset-ui/core';
import reducerIndex from 'spec/helpers/reducerIndex';

const mockDndContextProps: {
  onDragEnd?: (event: DragEndEvent) => void;
  onDragStart?: jest.Mock;
} = {};
jest.mock('@dnd-kit/core', () => {
  const actual = jest.requireActual('@dnd-kit/core');
  const { createElement } = jest.requireActual('react');
  return {
    ...actual,
    DndContext: (props: ComponentProps<typeof actual.DndContext>) => {
      if (props.onDragEnd) {
        mockDndContextProps.onDragEnd = props.onDragEnd;
      }
      return createElement(actual.DndContext, {
        ...props,
        onDragStart: () => mockDndContextProps.onDragStart?.(),
      });
    },
  };
});

jest.mock('src/SqlLab/components/SqlEditor', () =>
  // eslint-disable-next-line react/display-name
  ({ queryEditor }: { queryEditor: QueryEditor }) => (
    <div data-test="mock-sql-editor">{queryEditor.id}</div>
  ),
);

const setup = (overridesStore?: Store, initialState?: RootState) =>
  render(<TabbedSqlEditors />, {
    useRedux: true,
    initialState,
    ...(overridesStore && { store: overridesStore }),
  });

beforeEach(() => {
  fetchMock.get('glob:*/api/v1/database/*', {});
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
});

test('should removeQueryEditor', async () => {
  const { getByRole, getAllByRole, queryByText } = setup(
    undefined,
    initialState,
  );
  const tabCount = getAllByRole('tab').filter(
    tab => !tab.classList.contains('ant-tabs-tab-remove'),
  ).length;
  const tabList = getByRole('tablist');
  // Target the tab's own remove ("x") button by its antd class rather than
  // DOM order: the tab now also renders a "..." actions button ahead of it.
  const closeButton = tabList.querySelector<HTMLButtonElement>(
    'button.ant-tabs-tab-remove',
  );
  expect(closeButton).toBeInTheDocument();
  if (closeButton) {
    fireEvent.click(closeButton);
  }
  await waitFor(() =>
    expect(
      getAllByRole('tab').filter(
        tab => !tab.classList.contains('ant-tabs-tab-remove'),
      ).length,
    ).toEqual(tabCount - 1),
  );
  expect(
    queryByText(initialState.sqlLab.queryEditors[0].name),
  ).not.toBeInTheDocument();
});

test('should add new query editor', async () => {
  const { getAllByLabelText, getAllByRole } = setup(undefined, initialState);
  const tabCount = getAllByRole('tab').filter(
    tab => !tab.classList.contains('ant-tabs-tab-remove'),
  ).length;
  fireEvent.click(getAllByLabelText('Add tab')[0]);
  await waitFor(() =>
    expect(
      getAllByRole('tab').filter(
        tab => !tab.classList.contains('ant-tabs-tab-remove'),
      ).length,
    ).toEqual(tabCount + 1),
  );
  expect(
    getAllByRole('tab').filter(
      tab => !tab.classList.contains('ant-tabs-tab-remove'),
    )[tabCount],
  ).toHaveTextContent(/Untitled Query (\d+)+/);
});

test('should properly increment query tab name', async () => {
  const { getAllByLabelText, getAllByRole } = setup(undefined, initialState);
  const tabCount = getAllByRole('tab').filter(
    tab => !tab.classList.contains('ant-tabs-tab-remove'),
  ).length;
  const newTitle = newQueryTabName(initialState.sqlLab.queryEditors);
  fireEvent.click(getAllByLabelText('Add tab')[0]);
  await waitFor(() =>
    expect(
      getAllByRole('tab').filter(
        tab => !tab.classList.contains('ant-tabs-tab-remove'),
      ).length,
    ).toEqual(tabCount + 1),
  );
  expect(
    getAllByRole('tab').filter(
      tab => !tab.classList.contains('ant-tabs-tab-remove'),
    )[tabCount],
  ).toHaveTextContent(newTitle);
});

test('should handle select', async () => {
  const { getAllByRole } = setup(undefined, initialState);
  const tabs = getAllByRole('tab').filter(
    tab => !tab.classList.contains('ant-tabs-tab-remove'),
  );
  fireEvent.click(tabs[1]);
  await screen.findByText(extraQueryEditor1.id);
  expect(screen.getByText(extraQueryEditor1.id)).toBeInTheDocument();
});

test('should render', () => {
  const { getAllByRole } = setup(undefined, initialState);
  const tabs = getAllByRole('tab').filter(
    tab => !tab.classList.contains('ant-tabs-tab-remove'),
  );
  expect(tabs).toHaveLength(initialState.sqlLab.queryEditors.length);
});

test('should disable new tab when offline', () => {
  const { queryAllByLabelText } = setup(undefined, {
    ...initialState,
    sqlLab: {
      ...initialState.sqlLab,
      offline: true,
    },
  });
  expect(queryAllByLabelText('Add tab').length).toEqual(0);
});

test('should have an empty state when query editors is empty', async () => {
  const { getByText, getByRole } = setup(undefined, {
    ...initialState,
    sqlLab: {
      ...initialState.sqlLab,
      queryEditors: [
        {
          id: 1,
          name: 'Untitled Query 1',
          sql: '',
        },
      ],
      tabHistory: [],
    },
  });

  // Clear the new tab applied in componentDidMount and check the state of the empty tab
  const removeTabButton = getByRole('button', { name: 'remove' });
  fireEvent.click(removeTabButton);

  await waitFor(() =>
    expect(getByText('Add a new tab to create SQL Query')).toBeInTheDocument(),
  );
});

// The new-tab "+" button (NewTabButton) opens a dropdown of contributed
// actions when an extension registers something under sqllab.newTab, and
// otherwise falls back to adding a SQL editor tab directly. These tests cover
// that branching plus the resilience to a contributed-but-unregistered command.
const newTabDisposables: ReturnType<typeof menus.registerMenuItem>[] = [];

afterEach(() => {
  while (newTabDisposables.length) {
    newTabDisposables.pop()?.dispose();
  }
});

const contributeNewTabItem = (command: string) =>
  newTabDisposables.push(
    menus.registerMenuItem(
      { view: 'builtin.editor', command },
      ViewLocations.sqllab.newTab,
      'primary',
    ),
  );

test('new tab button opens a dropdown listing SQL Editor and the contributed item', async () => {
  contributeNewTabItem('ext.newTab');
  newTabDisposables.push(
    commands.registerCommand(
      { id: 'ext.newTab', title: 'Contributed Tab' },
      jest.fn(),
    ),
  );

  setup(undefined, initialState);

  fireEvent.click(screen.getAllByLabelText('Add tab')[0]);

  expect(await screen.findByText('SQL Editor')).toBeInTheDocument();
  expect(screen.getByText('Contributed Tab')).toBeInTheDocument();
});

test('new tab button runs the contributed command when its menu item is clicked', async () => {
  const handler = jest.fn();
  contributeNewTabItem('ext.newTab');
  newTabDisposables.push(
    commands.registerCommand(
      { id: 'ext.newTab', title: 'Contributed Tab' },
      handler,
    ),
  );

  const { getAllByRole } = setup(undefined, initialState);
  const tabCount = () =>
    getAllByRole('tab').filter(
      tab => !tab.classList.contains('ant-tabs-tab-remove'),
    ).length;
  const countBefore = tabCount();

  fireEvent.click(screen.getAllByLabelText('Add tab')[0]);
  fireEvent.click(await screen.findByText('Contributed Tab'));

  await waitFor(() => expect(handler).toHaveBeenCalledTimes(1));
  // Regression: `handler` is a no-op mock that never touches tabs itself, so
  // any tab appearing here can only be the bug's side effect. The dropdown
  // popup is DOM-portaled, but stays a React-tree descendant of the native
  // <button onClick={() => onEdit('add')}> that antd's Tabs wraps addIcon
  // in. React's synthetic events bubble along the React tree (piercing the
  // portal), so without stopping propagation in the popup, this click also
  // fired that ancestor's onEdit('add') and created an unwanted plain tab.
  expect(tabCount()).toEqual(countBefore);
});

test('clicking SQL Editor in the dropdown adds exactly one tab, not two', async () => {
  // Same regression as above, exercised via the built-in "SQL Editor" item
  // instead of a contributed one — this is the path a plain SQL tab actually
  // goes through once any extension contribution makes the dropdown appear
  // at all (with zero contributions, "+" adds a tab directly and never
  // renders this dropdown — see the no-contributions test below).
  contributeNewTabItem('ext.newTab');
  newTabDisposables.push(
    commands.registerCommand(
      { id: 'ext.newTab', title: 'Contributed Tab' },
      jest.fn(),
    ),
  );

  const { getAllByRole } = setup(undefined, initialState);
  const tabCount = () =>
    getAllByRole('tab').filter(
      tab => !tab.classList.contains('ant-tabs-tab-remove'),
    ).length;
  const countBefore = tabCount();

  fireEvent.click(screen.getAllByLabelText('Add tab')[0]);
  fireEvent.click(await screen.findByText('SQL Editor'));

  await waitFor(() => expect(tabCount()).toEqual(countBefore + 1));
  // Give any second (buggy) tab creation a chance to land before asserting
  // the count didn't grow further.
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(tabCount()).toEqual(countBefore + 1);
});

test('new tab button adds a tab directly when there are no contributions', async () => {
  const { getAllByLabelText, getAllByRole, queryByText } = setup(
    undefined,
    initialState,
  );
  const tabCount = getAllByRole('tab').filter(
    tab => !tab.classList.contains('ant-tabs-tab-remove'),
  ).length;

  fireEvent.click(getAllByLabelText('Add tab')[0]);

  // No dropdown appears; a new editor tab is created immediately.
  expect(queryByText('SQL Editor')).not.toBeInTheDocument();
  await waitFor(() =>
    expect(
      getAllByRole('tab').filter(
        tab => !tab.classList.contains('ant-tabs-tab-remove'),
      ).length,
    ).toEqual(tabCount + 1),
  );
});

test('new tab button skips a contributed item whose command is not registered', async () => {
  // Menu item registered, but its command never is — the item must be dropped
  // rather than throwing "Command not found" when the dropdown renders.
  contributeNewTabItem('ext.missing');

  setup(undefined, initialState);

  fireEvent.click(screen.getAllByLabelText('Add tab')[0]);

  expect(await screen.findByText('SQL Editor')).toBeInTheDocument();
  expect(screen.queryByText('ext.missing')).not.toBeInTheDocument();
});

test('new tab dropdown closes on a mousedown outside the button and menu', async () => {
  contributeNewTabItem('ext.newTab');
  newTabDisposables.push(
    commands.registerCommand(
      { id: 'ext.newTab', title: 'Contributed Tab' },
      jest.fn(),
    ),
  );

  setup(undefined, initialState);

  fireEvent.click(screen.getAllByLabelText('Add tab')[0]);
  const menu = () =>
    screen.getByText('Contributed Tab').closest('.ant-dropdown');
  await waitFor(() => expect(menu()).not.toHaveClass('ant-dropdown-hidden'));

  // trigger={[]} disables antd's own outside-click dismissal, so this is the
  // component's explicit window listener at work.
  fireEvent.mouseDown(document.body);

  await waitFor(() => expect(menu()).toHaveClass('ant-dropdown-hidden'));
});

test('new tab dropdown closes on Escape', async () => {
  contributeNewTabItem('ext.newTab');
  newTabDisposables.push(
    commands.registerCommand(
      { id: 'ext.newTab', title: 'Contributed Tab' },
      jest.fn(),
    ),
  );

  setup(undefined, initialState);

  fireEvent.click(screen.getAllByLabelText('Add tab')[0]);
  const menu = () =>
    screen.getByText('Contributed Tab').closest('.ant-dropdown');
  await waitFor(() => expect(menu()).not.toHaveClass('ant-dropdown-hidden'));

  fireEvent.keyDown(document.body, { key: 'Escape' });

  await waitFor(() => expect(menu()).toHaveClass('ant-dropdown-hidden'));
});

test('new tab button opens the dropdown on keyboard activation', async () => {
  contributeNewTabItem('ext.newTab');
  newTabDisposables.push(
    commands.registerCommand(
      { id: 'ext.newTab', title: 'Contributed Tab' },
      jest.fn(),
    ),
  );

  setup(undefined, initialState);

  const [addButton] = screen.getAllByLabelText('Add tab');
  addButton.focus();
  // Enter on a focused native button synthesizes a click, which the
  // capture-phase listener intercepts just like a mouse click.
  await userEvent.type(addButton, '{enter}', { skipClick: true });

  expect(await screen.findByText('Contributed Tab')).toBeInTheDocument();
});

test('empty state add control opens the dropdown instead of creating a plain tab', async () => {
  contributeNewTabItem('ext.newTab');
  newTabDisposables.push(
    commands.registerCommand(
      { id: 'ext.newTab', title: 'Contributed Tab' },
      jest.fn(),
    ),
  );

  setup(undefined, {
    ...initialState,
    sqlLab: { ...initialState.sqlLab, queryEditors: [], tabHistory: [] },
  } as RootState);

  fireEvent.click(await screen.findByTestId('add-tab-icon'));

  expect(await screen.findByText('SQL Editor')).toBeInTheDocument();
  expect(screen.getByText('Contributed Tab')).toBeInTheDocument();
});

test('new tab button ignores clicks while extensions load, then opens the dropdown once ready', async () => {
  const resetLoader = () => {
    (ExtensionsLoader as unknown as { instance?: ExtensionsLoader }).instance =
      undefined;
  };
  const previousFlags = window.featureFlags;
  window.featureFlags = { ...previousFlags, ENABLE_EXTENSIONS: true };
  resetLoader();
  let resolveList: (value: unknown) => void = () => {};
  const getSpy = jest.spyOn(SupersetClient, 'get').mockReturnValue(
    new Promise(resolve => {
      resolveList = resolve;
    }) as ReturnType<typeof SupersetClient.get>,
  );
  try {
    contributeNewTabItem('ext.newTab');
    newTabDisposables.push(
      commands.registerCommand(
        { id: 'ext.newTab', title: 'Contributed Tab' },
        jest.fn(),
      ),
    );
    ExtensionsLoader.getInstance().initializeExtensions();

    const { getAllByRole } = setup(undefined, initialState);
    const tabCount = () =>
      getAllByRole('tab').filter(
        tab => !tab.classList.contains('ant-tabs-tab-remove'),
      ).length;
    const countBefore = tabCount();

    fireEvent.click(screen.getAllByLabelText('Add tab')[0]);
    expect(screen.queryByText('Contributed Tab')).not.toBeInTheDocument();
    expect(tabCount()).toEqual(countBefore);

    resolveList({ json: { result: [] } });
    await waitFor(() =>
      expect(ExtensionsLoader.getInstance().isReady()).toBe(true),
    );

    fireEvent.click(screen.getAllByLabelText('Add tab')[0]);
    expect(await screen.findByText('Contributed Tab')).toBeInTheDocument();
  } finally {
    getSpy.mockRestore();
    window.featureFlags = previousFlags;
    resetLoader();
  }
});

test('tabs can be dragged', () => {
  const { getAllByRole } = setup(undefined, initialState);
  const tabs = getAllByRole('tab').filter(
    tab => !tab.classList.contains('ant-tabs-tab-remove'),
  );
  tabs.forEach(tab =>
    expect(tab.closest('[data-test="sqllab-draggable-tab"]')).not.toBeNull(),
  );
});

test('dropping a tab on another moves it to that place', async () => {
  const store = createStore(initialState, reducerIndex);
  const { getAllByRole } = setup(store);
  const ids = initialState.sqlLab.queryEditors.map(({ id }) => id);

  act(() => {
    mockDndContextProps.onDragEnd!({
      active: { id: ids[2] },
      over: { id: ids[0] },
    } as unknown as DragEndEvent);
  });

  await waitFor(() =>
    expect(
      (store.getState() as unknown as RootState).sqlLab.queryEditors.map(
        ({ id }: QueryEditor) => id,
      ),
    ).toEqual([ids[2], ids[0], ids[1]]),
  );
  const names = getAllByRole('tab')
    .filter(tab => !tab.classList.contains('ant-tabs-tab-remove'))
    .map(tab => tab.textContent);
  expect(names[0]).toContain(initialState.sqlLab.queryEditors[2].name);
});

// Presses on `target`, moves the pointer sideways by `distance` and releases.
const dragBy = async (target: Element, distance: number) => {
  // JSDOM may not implement PointerEvent, so build it from a MouseEvent.
  const pointer = (type: string, clientX: number) =>
    Object.defineProperty(
      new MouseEvent(type, {
        bubbles: true,
        cancelable: true,
        button: 0,
        clientX,
        clientY: 0,
      }),
      'isPrimary',
      { value: true },
    );
  fireEvent(target, pointer('pointerdown', 100));
  await act(async () => {
    fireEvent(document, pointer('pointermove', 100 + distance));
  });
  await act(async () => {
    fireEvent(document, pointer('pointermove', 100 + distance));
  });
  await act(async () => {
    fireEvent(document, pointer('pointerup', 100 + distance));
  });
};

const dragStartSetup = () => {
  setup(undefined, initialState);
  mockDndContextProps.onDragStart = jest.fn();
  return {
    dragStart: mockDndContextProps.onDragStart,
    title: screen.getAllByTestId('sql-editor-tab-title')[0],
  };
};

test('a tab drag starts only once the pointer moves past the threshold', async () => {
  const { dragStart, title } = dragStartSetup();

  await dragBy(title, 3);
  expect(dragStart).not.toHaveBeenCalled();

  await dragBy(title, 20);
  expect(dragStart).toHaveBeenCalledTimes(1);
});

test('dragging inside the rename modal does not drag the tab', async () => {
  const { dragStart, title } = dragStartSetup();
  fireEvent.doubleClick(title);

  await dragBy(await screen.findByTestId('rename-tab-input'), 20);
  expect(dragStart).not.toHaveBeenCalled();
});

test('dragging inside the tab actions menu does not drag the tab', async () => {
  const { dragStart, title } = dragStartSetup();
  fireEvent.click(
    title
      .closest('[data-test="sql-editor-tab-header"]')!
      .querySelector('button')!,
  );

  await dragBy(await screen.findByTestId('rename-tab-menu-option'), 20);
  expect(dragStart).not.toHaveBeenCalled();
});

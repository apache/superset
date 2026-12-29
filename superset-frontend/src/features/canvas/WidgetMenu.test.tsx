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
import { renderHook } from '@testing-library/react';
import {
  act,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { commands, menus, WIDGET_MENU_LOCATION } from 'src/core';
import type { Disposable } from 'src/core/models';
import {
  HostedWidgetMenu,
  MenuContextScope,
  useMenuContexts,
} from './WidgetMenu';
import WithQuery from './WithQuery';

const widget = { canvasId: 7, nodeId: 'kpi' };
const widgetType = 'extensions.acme.kpi.kpi';

const registered: Disposable[] = [];
afterEach(() => registered.splice(0).forEach(item => item.dispose()));

const register = (id: string, title: string, view: string, when?: string) => {
  const run = jest.fn();
  registered.push(
    commands.registerCommand({ id, title }, run),
    menus.registerMenuItem(
      { view, command: id, ...(when === undefined ? {} : { when }) },
      WIDGET_MENU_LOCATION,
      'primary',
    ),
  );
  return run;
};

const renderMenu = (
  props: Partial<Parameters<typeof HostedWidgetMenu>[0]> = {},
  child = <div>kpi</div>,
) =>
  render(
    <HostedWidgetMenu
      widget={widget}
      widgetType={widgetType}
      container={false}
      {...props}
    >
      {child}
    </HostedWidgetMenu>,
    { useRedux: true, useRouter: true },
  );

const openMenu = () =>
  userEvent.click(screen.getByRole('button', { name: 'More Options' }));

test('a widget with nothing to offer has no menu', () => {
  renderMenu();

  expect(screen.getByText('kpi')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'More Options' })).toBeNull();
});

test("an extension's item for the widget's type runs its command on the widget", async () => {
  const run = register('acme.kpi.copy', 'Copy value', widgetType);
  renderMenu();

  await openMenu();
  await userEvent.click(await screen.findByText('Copy value'));

  expect(run).toHaveBeenCalledWith(widget);
});

test('an item for every widget shows, one for another type does not', async () => {
  register('acme.share', 'Send to chat', '*');
  register('acme.other', 'Other type only', 'echarts');
  renderMenu();

  await openMenu();

  expect(await screen.findByText('Send to chat')).toBeInTheDocument();
  expect(screen.queryByText('Other type only')).toBeNull();
});

test('a container gets no extension items', () => {
  register('acme.share', 'Send to chat', '*');
  renderMenu({ container: true });

  expect(screen.queryByRole('button', { name: 'More Options' })).toBeNull();
});

test('an item whose command is not registered is left out', () => {
  registered.push(
    menus.registerMenuItem(
      { view: '*', command: 'acme.missing' },
      WIDGET_MENU_LOCATION,
      'primary',
    ),
  );
  renderMenu();

  expect(screen.queryByRole('button', { name: 'More Options' })).toBeNull();
});

test("a data widget's query and the extensions' items share one menu", async () => {
  register('acme.share', 'Send to chat', '*');
  renderMenu(
    {},
    <WithQuery query="SELECT 1" language="sql" datasource="13__table">
      <div>chart</div>
    </WithQuery>,
  );

  expect(screen.getAllByRole('button', { name: 'More Options' })).toHaveLength(
    1,
  );
  await openMenu();
  expect(await screen.findByText('View query')).toBeInTheDocument();
  expect(screen.getByText('Send to chat')).toBeInTheDocument();
});

test("a semantic view's request is shown as sent, with no dataset formatting", async () => {
  renderMenu(
    {},
    <WithQuery
      query="-- sql\nSELECT 1"
      language="sql"
      datasource="4__semantic_view"
    >
      <div>chart</div>
    </WithQuery>,
  );

  await openMenu();
  await userEvent.click(await screen.findByText('View query'));

  expect(await screen.findByText(/SELECT 1/)).toBeInTheDocument();
  expect(screen.queryByText('View in SQL Lab')).toBeNull();
  expect(screen.queryByText('formatted')).toBeNull();
});

test('an item whose command registers after the menu shows up then', async () => {
  registered.push(
    menus.registerMenuItem(
      { view: '*', command: 'acme.late' },
      WIDGET_MENU_LOCATION,
      'primary',
    ),
  );
  renderMenu();
  expect(screen.queryByRole('button', { name: 'More Options' })).toBeNull();

  act(() => {
    registered.push(
      commands.registerCommand({ id: 'acme.late', title: 'Late' }, jest.fn()),
    );
  });

  await openMenu();
  expect(await screen.findByText('Late')).toBeInTheDocument();
});

test('an item with a context key shows only while the widget holds that key', async () => {
  register('acme.kpi.copy', 'Copy value', widgetType, 'acme.kpi.hasValue');
  register('acme.share', 'Send to chat', '*');
  const { rerender } = renderMenu();

  await openMenu();
  expect(await screen.findByText('Send to chat')).toBeInTheDocument();
  expect(screen.queryByText('Copy value')).toBeNull();

  rerender(
    <HostedWidgetMenu
      widget={widget}
      widgetType={widgetType}
      container={false}
      contextKeys={['acme.kpi.hasValue']}
    >
      <div>kpi</div>
    </HostedWidgetMenu>,
  );
  await openMenu();
  expect(await screen.findByText('Copy value')).toBeInTheDocument();

  rerender(
    <HostedWidgetMenu
      widget={widget}
      widgetType={widgetType}
      container={false}
      contextKeys={[]}
    >
      <div>kpi</div>
    </HostedWidgetMenu>,
  );
  // The second click closed the menu; a closed one keeps its old items.
  await openMenu();
  await waitFor(() => expect(screen.queryByText('Copy value')).toBeNull());
  expect(screen.getByText('Send to chat')).toBeInTheDocument();
});

test("a widget's context keys are kept for its type, and dropped once it leaves the canvas or changes type", () => {
  const { result, rerender } = renderHook(
    ({ widgetTypes }) => useMenuContexts(widgetTypes),
    {
      initialProps: {
        widgetTypes: { kpi: widgetType, other: 'echarts' } as Record<
          string,
          string
        >,
      },
    },
  );
  const setKeys = result.current.setterOf('kpi', widgetType);
  // One setter per widget, so a renderer's effect does not run again for it.
  expect(result.current.setterOf('kpi', widgetType)).toBe(setKeys);

  act(() => setKeys(['acme.kpi.hasValue']));
  expect(result.current.keysOf('kpi', widgetType)).toEqual([
    'acme.kpi.hasValue',
  ]);
  expect(result.current.keysOf('kpi', 'echarts')).toEqual([]);
  expect(result.current.keysOf('other', 'echarts')).toEqual([]);

  // The placement leaves, then a new one takes its id.
  rerender({ widgetTypes: { other: 'echarts' } });
  rerender({ widgetTypes: { kpi: widgetType, other: 'echarts' } });
  expect(result.current.keysOf('kpi', widgetType)).toEqual([]);
});

test("a renderer's context keys leave when it unmounts", () => {
  const { result } = renderHook(() =>
    useMenuContexts({ kpi: widgetType } as Record<string, string>),
  );
  const setKeys = result.current.setterOf('kpi', widgetType);
  const { unmount } = render(
    <MenuContextScope setMenuContext={setKeys}>
      <div>kpi</div>
    </MenuContextScope>,
  );
  act(() => setKeys(['acme.kpi.hasValue']));
  expect(result.current.keysOf('kpi', widgetType)).toEqual([
    'acme.kpi.hasValue',
  ]);

  act(() => unmount());
  expect(result.current.keysOf('kpi', widgetType)).toEqual([]);
});

test('clearing a placement keeps the keys of the type that took it over', () => {
  const { result, rerender } = renderHook(
    ({ widgetTypes }) => useMenuContexts(widgetTypes),
    {
      initialProps: {
        widgetTypes: { kpi: widgetType } as Record<string, string>,
      },
    },
  );
  const clearOld = result.current.setterOf('kpi', widgetType);
  rerender({ widgetTypes: { kpi: 'echarts' } });
  act(() => result.current.setterOf('kpi', 'echarts')(['acme.chart.hasValue']));
  act(() => clearOld([]));
  expect(result.current.keysOf('kpi', 'echarts')).toEqual([
    'acme.chart.hasValue',
  ]);
});

test('a draft offers editing the title and format, which opens the editor', async () => {
  const onEdit = jest.fn();
  renderMenu({ onEdit });

  openMenu();
  await userEvent.click(await screen.findByText('Edit title and format'));

  expect(onEdit).toHaveBeenCalledTimes(1);
});

test('outside a draft there is nothing to edit', () => {
  renderMenu();

  expect(screen.queryByRole('button', { name: 'More Options' })).toBeNull();
});

test("a renderer's context keys are read back only for that renderer, and its clearing leaves the next one's", () => {
  const OldRenderer = () => null;
  const NewRenderer = () => null;
  const { result } = renderHook(() =>
    useMenuContexts({ kpi: widgetType } as Record<string, string>),
  );
  const clearOld = result.current.setterOf('kpi', widgetType, OldRenderer);
  act(() => clearOld(['acme.kpi.hasValue']));
  expect(result.current.setterOf('kpi', widgetType, OldRenderer)).toBe(
    clearOld,
  );
  expect(result.current.keysOf('kpi', widgetType, NewRenderer)).toEqual([]);

  act(() =>
    result.current.setterOf('kpi', widgetType, NewRenderer)(['acme.kpi.new']),
  );
  act(() => clearOld([]));
  expect(result.current.keysOf('kpi', widgetType, NewRenderer)).toEqual([
    'acme.kpi.new',
  ]);
  expect(result.current.keysOf('kpi', widgetType, OldRenderer)).toEqual([]);
});

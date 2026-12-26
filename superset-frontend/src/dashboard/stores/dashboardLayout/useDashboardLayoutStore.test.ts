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

import type {
  DashboardLayout,
  LayoutItem,
  LayoutItemMeta,
} from 'src/dashboard/types';
import {
  DASHBOARD_ROOT_ID,
  NEW_COMPONENTS_SOURCE_ID,
} from 'src/dashboard/util/constants';
import {
  DASHBOARD_GRID_TYPE,
  DASHBOARD_ROOT_TYPE,
  TABS_TYPE,
  TAB_TYPE,
} from 'src/dashboard/util/componentTypes';
import {
  fillTabUrlNames,
  getTabUrlNames,
  resolveActiveTabs,
} from 'src/dashboard/util/tabUrlNames';
import type { DropResult } from 'src/dashboard/components/dnd/dragDroppableConfig';
import { useDashboardLayoutStore } from './useDashboardLayoutStore';
import { normalizeLayoutForSave, undoLayout } from './actions';
import { useDashboardStateStore } from '../dashboardState';

// zundo's temporal middleware uses zustand internals at store-creation time, so
// the zustand auto-mock breaks it; load the real implementation instead.
jest.unmock('zustand');

const store = useDashboardLayoutStore;

/** Builds a typed LayoutItem fixture with sensible defaults. */
const makeLayoutItem = (
  partial: Partial<LayoutItem> & Pick<LayoutItem, 'id'>,
): LayoutItem => ({
  type: 'ROW',
  children: [],
  meta: {} as LayoutItemMeta,
  ...partial,
});

const node = (
  id: string,
  type: string,
  children: string[] = [],
  meta = {},
): LayoutItem => ({ id, type, children, meta }) as unknown as LayoutItem;

const moveInStore = (layout: DashboardLayout, dropResult: object) => {
  store.getState().setLayout(layout);
  store.getState().moveComponent(dropResult as unknown as DropResult);
  return store.getState().layout;
};

const updateInStore = (
  layout: DashboardLayout,
  nextComponents: DashboardLayout,
) => {
  store.getState().setLayout(layout);
  store.getState().updateComponents(nextComponents);
  return store.getState().layout;
};

beforeEach(() => {
  store.setState({ layout: {} });
  store.temporal.getState().clear();
});

test('starts with empty layout', () => {
  expect(store.getState().layout).toEqual({});
});

test('setLayout replaces layout entirely', () => {
  store.getState().setLayout({
    DASHBOARD_ROOT_ID: makeLayoutItem({
      id: 'DASHBOARD_ROOT_ID',
      type: 'ROOT',
      children: ['GRID_ID'],
    }),
    GRID_ID: makeLayoutItem({ id: 'GRID_ID', type: 'GRID' }),
  });
  expect(Object.keys(store.getState().layout)).toContain('DASHBOARD_ROOT_ID');
  expect(Object.keys(store.getState().layout)).toContain('GRID_ID');
});

test('updateComponents merges into existing layout', () => {
  store.getState().setLayout({
    A: makeLayoutItem({ id: 'A', type: 'ROW' }),
  });
  store.getState().updateComponents({
    B: makeLayoutItem({ id: 'B', type: 'CHART' }),
  });
  expect(store.getState().layout.A).toBeDefined();
  expect(store.getState().layout.B).toBeDefined();
});

test('undo restores previous layout', () => {
  store.getState().setLayout({ V1: makeLayoutItem({ id: 'V1' }) });
  store.getState().updateComponents({ V2: makeLayoutItem({ id: 'V2' }) });

  expect(store.getState().layout.V2).toBeDefined();

  store.temporal.getState().undo();
  expect(store.getState().layout.V2).toBeUndefined();
  expect(store.getState().layout.V1).toBeDefined();
});

test('undoLayout refuses to restore a rootless layout snapshot (W5)', () => {
  // A rootless layout enters history...
  store.getState().setLayout({ V1: makeLayoutItem({ id: 'V1' }) });
  // ...then a valid rooted layout becomes current.
  store.getState().setLayout({
    [DASHBOARD_ROOT_ID]: makeLayoutItem({
      id: DASHBOARD_ROOT_ID,
      type: 'ROOT',
    }),
  });

  undoLayout();

  // The guard blocked the undo; the rooted layout is preserved.
  expect(store.getState().layout[DASHBOARD_ROOT_ID]).toBeDefined();
  expect(store.getState().layout.V1).toBeUndefined();
});

test('redo re-applies undone change', () => {
  store.getState().setLayout({ R1: makeLayoutItem({ id: 'R1' }) });
  store.getState().updateComponents({ R2: makeLayoutItem({ id: 'R2' }) });

  store.temporal.getState().undo();
  expect(store.getState().layout.R2).toBeUndefined();

  store.temporal.getState().redo();
  expect(store.getState().layout.R2).toBeDefined();
});

test('clear resets undo/redo history', () => {
  store.getState().setLayout({ C1: makeLayoutItem({ id: 'C1' }) });
  store.getState().updateComponents({ C2: makeLayoutItem({ id: 'C2' }) });

  expect(store.temporal.getState().pastStates.length).toBeGreaterThan(0);

  store.temporal.getState().clear();
  expect(store.temporal.getState().pastStates.length).toBe(0);
  expect(store.temporal.getState().futureStates.length).toBe(0);
});

test('subscribeWithSelector fires on layout change', () => {
  const listener = jest.fn();
  const unsub = store.subscribe(s => s.layout, listener);

  store.getState().setLayout({ S1: makeLayoutItem({ id: 'S1' }) });
  expect(listener).toHaveBeenCalledTimes(1);

  unsub();
});

test('deleteComponent removes the component and its children', () => {
  store.getState().setLayout({
    ROW: makeLayoutItem({ id: 'ROW', type: 'ROW', children: ['CHART'] }),
    CHART: makeLayoutItem({ id: 'CHART', type: 'CHART' }),
  });
  store.getState().deleteComponent('CHART', 'ROW');

  expect(store.getState().layout.CHART).toBeUndefined();
  expect(store.getState().layout.ROW.children).toEqual([]);
});

test('layout mutations flag unsaved changes and create undo history', () => {
  useDashboardStateStore.setState({ hasUnsavedChanges: false });
  store.getState().setLayout({
    ROW: makeLayoutItem({ id: 'ROW', type: 'ROW', children: ['CHART'] }),
    CHART: makeLayoutItem({ id: 'CHART', type: 'CHART' }),
  });
  store.temporal.getState().clear();

  store.getState().deleteComponent('CHART', 'ROW');

  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(true);
  expect(store.temporal.getState().pastStates.length).toBeGreaterThan(0);
});

test('resizeComponent updates width and height', () => {
  store.getState().setLayout({
    CHART: makeLayoutItem({
      id: 'CHART',
      type: 'CHART',
      meta: { width: 4, height: 20 } as LayoutItemMeta,
    }),
  });
  store.getState().resizeComponent({ id: 'CHART', width: 6, height: 30 });

  expect(store.getState().layout.CHART.meta.width).toBe(6);
  expect(store.getState().layout.CHART.meta.height).toBe(30);
});

test('updateDashboardTitle sets the header text', () => {
  store.getState().setLayout({
    HEADER_ID: makeLayoutItem({
      id: 'HEADER_ID',
      type: 'HEADER',
      meta: { text: 'Old' } as LayoutItemMeta,
    }),
  });
  store.getState().updateDashboardTitle('New Title');

  expect(store.getState().layout.HEADER_ID.meta.text).toBe('New Title');
});

test('new tabs derive their URL names from the title at save time', () => {
  const layout = {
    [DASHBOARD_ROOT_ID]: {
      id: DASHBOARD_ROOT_ID,
      type: DASHBOARD_ROOT_TYPE,
      children: ['TABS-root'],
    },
    'TABS-root': { id: 'TABS-root', type: TABS_TYPE, children: ['TAB-first'] },
    'TAB-first': {
      id: 'TAB-first',
      type: TAB_TYPE,
      children: [],
      meta: { text: 'Sales', urlName: 'sales' },
    },
  };
  store.getState().setLayout(layout as unknown as DashboardLayout);
  store.getState().createComponent({
    source: { id: NEW_COMPONENTS_SOURCE_ID, type: '' },
    destination: { id: 'TABS-root', type: TABS_TYPE, index: 1 },
    dragging: { id: 'NEW_TAB', type: TAB_TYPE },
  } as unknown as DropResult);
  const result = store.getState().layout;
  const [, newTabId] = result['TABS-root'].children;
  expect(result[newTabId].meta.urlName).toBeUndefined();
  const titled = updateInStore(result, {
    [newTabId]: {
      ...result[newTabId],
      meta: { ...result[newTabId].meta, text: 'EMEA' },
    },
  });
  expect(getTabUrlNames(titled)[newTabId]).toBe('emea');
  normalizeLayoutForSave();
  const saved = store.getState().layout;
  expect(saved[newTabId].meta.urlName).toBe('emea');
  expect(titled[newTabId].meta.urlName).toBeUndefined();
  expect(result['TAB-first'].meta.urlName).toBe('sales');
  expect(layout['TAB-first'].meta).toEqual({ text: 'Sales', urlName: 'sales' });
});

test.each([false, true])(
  'moving a tab group does not claim destination history (existing alias: %s)',
  existingAlias => {
    const layout = {
      ROOT_ID: node('ROOT_ID', DASHBOARD_ROOT_TYPE, ['GRID_ID']),
      GRID_ID: node('GRID_ID', DASHBOARD_GRID_TYPE, ['TABS-root']),
      'TABS-root': node('TABS-root', TABS_TYPE, ['TAB-parent', 'TAB-existing']),
      'TAB-parent': node('TAB-parent', TAB_TYPE, ['TABS-moved'], {
        text: 'Regions',
        urlName: 'regions',
      }),
      'TAB-existing': node('TAB-existing', TAB_TYPE, [], {
        text: 'Sales',
        urlName: existingAlias ? 'income' : 'sales',
        previousUrlNames: existingAlias ? ['sales'] : [],
      }),
      'TABS-moved': node('TABS-moved', TABS_TYPE, ['TAB-moved']),
      'TAB-moved': node('TAB-moved', TAB_TYPE, [], {
        text: 'Sales',
        urlName: existingAlias ? 'revenue' : 'sales',
        previousUrlNames: existingAlias ? ['sales', 'old-name'] : ['revenue'],
      }),
    };
    const moved = moveInStore(layout, {
      source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
      destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 0 },
      dragging: { id: 'TABS-moved', type: TABS_TYPE },
    });
    expect(getTabUrlNames(moved)['TAB-existing']).toBe(
      existingAlias ? 'income' : 'sales',
    );
    expect(getTabUrlNames(moved)['TAB-moved']).toBe(
      existingAlias ? 'revenue' : 'sales-2',
    );
    expect(resolveActiveTabs(moved, ['sales']).tabIds).toEqual([
      'TAB-existing',
    ]);
    expect(moved['TAB-moved'].meta.previousUrlNames).toEqual(
      existingAlias ? ['old-name'] : ['revenue'],
    );
    const renamed = updateInStore(moved, {
      'TAB-existing': {
        ...moved['TAB-existing'],
        meta: {
          text: 'Sales',
          urlName: 'income',
          previousUrlNames: ['sales'],
        },
      },
    });
    expect(resolveActiveTabs(renamed, ['sales']).tabIds).toEqual([
      'TAB-existing',
    ]);
    expect(resolveActiveTabs(moved, ['sales']).tabIds).toEqual([
      'TAB-existing',
    ]);
    const filled = { ...moved };
    fillTabUrlNames(filled);
    expect(filled['TAB-existing'].meta.urlName).toBe(
      existingAlias ? 'income' : 'sales',
    );
    expect(layout['TAB-moved'].meta.urlName).toBe(
      existingAlias ? 'revenue' : 'sales',
    );
  },
);

test('the real store freezes new tab URL names on save before a later title edit', () => {
  const layout: DashboardLayout = {
    ROOT_ID: node('ROOT_ID', DASHBOARD_ROOT_TYPE, ['TABS-root']),
    'TABS-root': node('TABS-root', TABS_TYPE, ['TAB-new']),
    'TAB-new': node('TAB-new', TAB_TYPE, [], { text: 'Tab' }),
  };
  store.getState().setLayout(layout);
  const editTitle = (text: string) => {
    const tab = store.getState().layout['TAB-new'];
    store.getState().updateComponents({
      'TAB-new': { ...tab, meta: { ...tab.meta, text } },
    });
  };
  editTitle('EMEA');
  normalizeLayoutForSave();
  expect(store.getState().layout['TAB-new'].meta.urlName).toBe('emea');
  editTitle('Europe');
  expect(getTabUrlNames(store.getState().layout)['TAB-new']).toBe('emea');
  expect(layout['TAB-new'].meta).toEqual({ text: 'Tab' });
});

test('save-time layout normalization does not add undo steps on repeated saves', () => {
  store.getState().setLayout({
    ROOT_ID: node('ROOT_ID', DASHBOARD_ROOT_TYPE, ['TAB-new']),
    'TAB-new': node('TAB-new', TAB_TYPE, [], { text: 'EMEA' }),
  });
  store.temporal.getState().clear();
  normalizeLayoutForSave();
  expect(store.getState().layout['TAB-new'].meta.urlName).toBe('emea');
  expect(store.temporal.getState().pastStates).toHaveLength(0);
  normalizeLayoutForSave();
  expect(store.temporal.getState().pastStates).toHaveLength(0);
});

test('moving an unsaved tab does not take the derived name of a resident tab', () => {
  const layout = {
    ROOT_ID: node('ROOT_ID', DASHBOARD_ROOT_TYPE, ['GRID_ID']),
    GRID_ID: node('GRID_ID', DASHBOARD_GRID_TYPE, ['TABS-root']),
    'TABS-root': node('TABS-root', TABS_TYPE, ['TAB-parent', 'TAB-existing']),
    'TAB-parent': node('TAB-parent', TAB_TYPE, ['TABS-moved'], {
      text: 'Regions',
    }),
    'TAB-existing': node('TAB-existing', TAB_TYPE, [], { text: 'Sales' }),
    'TABS-moved': node('TABS-moved', TABS_TYPE, ['TAB-moved', 'TAB-other']),
    'TAB-moved': node('TAB-moved', TAB_TYPE, [], { text: 'Sales' }),
    'TAB-other': node('TAB-other', TAB_TYPE, [], { text: 'Other' }),
  };
  expect(getTabUrlNames(layout)['TAB-existing']).toBe('sales');
  expect(getTabUrlNames(layout)['TAB-moved']).toBe('sales');

  // The moved group lands ahead of the resident tab in layout order.
  const moved = moveInStore(layout, {
    source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
    destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 0 },
    dragging: { id: 'TABS-moved', type: TABS_TYPE },
  });

  expect(getTabUrlNames(moved)['TAB-existing']).toBe('sales');
  expect(getTabUrlNames(moved)['TAB-moved']).toBe('sales-2');
  // A tab whose derived name is free in its new scope stays title-derived.
  expect(moved['TAB-other'].meta.urlName).toBeUndefined();
  expect(moved['TAB-existing'].meta.urlName).toBeUndefined();
  const filled = { ...moved };
  fillTabUrlNames(filled);
  expect(filled['TAB-existing'].meta.urlName).toBe('sales');
  expect(filled['TAB-moved'].meta.urlName).toBe('sales-2');
});

test('moving a group keeps stored names ahead of unsaved siblings', () => {
  const layout = {
    ROOT_ID: node('ROOT_ID', DASHBOARD_ROOT_TYPE, ['GRID_ID']),
    GRID_ID: node('GRID_ID', DASHBOARD_GRID_TYPE, ['TABS-root']),
    'TABS-root': node('TABS-root', TABS_TYPE, ['TAB-parent']),
    'TAB-parent': node('TAB-parent', TAB_TYPE, ['TABS-moved'], {
      text: 'Regions',
    }),
    'TABS-moved': node('TABS-moved', TABS_TYPE, ['TAB-unsaved', 'TAB-saved']),
    'TAB-unsaved': node('TAB-unsaved', TAB_TYPE, [], { text: 'Sales' }),
    'TAB-saved': node('TAB-saved', TAB_TYPE, [], {
      text: 'Sales',
      urlName: 'sales',
    }),
  };
  expect(getTabUrlNames(layout)['TAB-unsaved']).toBe('sales-2');

  const moved = moveInStore(layout, {
    source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
    destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 0 },
    dragging: { id: 'TABS-moved', type: TABS_TYPE },
  });

  expect(moved['TAB-saved'].meta.urlName).toBe('sales');
  expect(getTabUrlNames(moved)['TAB-saved']).toBe('sales');
  expect(getTabUrlNames(moved)['TAB-unsaved']).toBe('sales-2');
  // No resident needed protecting, so the unsaved tab still follows its title.
  expect(moved['TAB-unsaved'].meta.urlName).toBeUndefined();
  const renamed = updateInStore(moved, {
    'TAB-unsaved': {
      ...moved['TAB-unsaved'],
      meta: { ...moved['TAB-unsaved'].meta, text: 'Forecast' },
    },
  });
  expect(getTabUrlNames(renamed)['TAB-unsaved']).toBe('forecast');
});

test.each([
  [
    'duplicate stored names',
    { text: 'Sales', urlName: 'sales' },
    { text: 'Revenue', urlName: 'sales' },
  ],
  [
    'a derived suffix that a resident uses',
    { text: 'Sales', urlName: 'sales' },
    { text: 'Sales 2' },
  ],
])('moving an unsaved tab keeps resident names with %s', (_, first, second) => {
  const layout = {
    ROOT_ID: node('ROOT_ID', DASHBOARD_ROOT_TYPE, ['GRID_ID']),
    GRID_ID: node('GRID_ID', DASHBOARD_GRID_TYPE, ['TABS-root']),
    'TABS-root': node('TABS-root', TABS_TYPE, [
      'TAB-parent',
      'TAB-first',
      'TAB-second',
    ]),
    'TAB-parent': node('TAB-parent', TAB_TYPE, ['TABS-moved'], {
      text: 'Regions',
    }),
    'TAB-first': node('TAB-first', TAB_TYPE, [], first),
    'TAB-second': node('TAB-second', TAB_TYPE, [], second),
    'TABS-moved': node('TABS-moved', TABS_TYPE, ['TAB-moved', 'TAB-other']),
    'TAB-moved': node('TAB-moved', TAB_TYPE, [], { text: 'Sales' }),
    'TAB-other': node('TAB-other', TAB_TYPE, [], { text: 'Other' }),
  };
  const before = getTabUrlNames(layout);

  const moved = moveInStore(layout, {
    source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
    destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 0 },
    dragging: { id: 'TABS-moved', type: TABS_TYPE },
  });

  const after = getTabUrlNames(moved);
  expect(after['TAB-first']).toBe(before['TAB-first']);
  expect(after['TAB-second']).toBe(before['TAB-second']);
  expect(after['TAB-moved']).toBe('sales-3');
});

test('an unsaved tab moved ahead of a stored name still follows its title', () => {
  const layout = {
    ROOT_ID: node('ROOT_ID', DASHBOARD_ROOT_TYPE, ['GRID_ID']),
    GRID_ID: node('GRID_ID', DASHBOARD_GRID_TYPE, ['TABS-root']),
    'TABS-root': node('TABS-root', TABS_TYPE, ['TAB-parent', 'TAB-existing']),
    'TAB-parent': node('TAB-parent', TAB_TYPE, ['TABS-moved'], {
      text: 'Regions',
    }),
    'TAB-existing': node('TAB-existing', TAB_TYPE, [], {
      text: 'Sales',
      urlName: 'sales',
    }),
    'TABS-moved': node('TABS-moved', TABS_TYPE, ['TAB-moved', 'TAB-other']),
    'TAB-moved': node('TAB-moved', TAB_TYPE, [], { text: 'Sales' }),
    'TAB-other': node('TAB-other', TAB_TYPE, [], { text: 'Other' }),
  };
  const moved = moveInStore(layout, {
    source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
    destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 0 },
    dragging: { id: 'TABS-moved', type: TABS_TYPE },
  });
  expect(getTabUrlNames(moved)['TAB-existing']).toBe('sales');
  expect(getTabUrlNames(moved)['TAB-moved']).toBe('sales-2');
  expect(moved['TAB-moved'].meta.urlName).toBeUndefined();

  const renamed = updateInStore(moved, {
    'TAB-moved': {
      ...moved['TAB-moved'],
      meta: { ...moved['TAB-moved'].meta, text: 'Forecast' },
    },
  });
  expect(getTabUrlNames(renamed)['TAB-moved']).toBe('forecast');
  expect(getTabUrlNames(renamed)['TAB-existing']).toBe('sales');
});

test('an unsaved tab moved after a same-named unsaved tab still follows its title', () => {
  const layout = {
    ROOT_ID: node('ROOT_ID', DASHBOARD_ROOT_TYPE, ['GRID_ID']),
    GRID_ID: node('GRID_ID', DASHBOARD_GRID_TYPE, ['TABS-root']),
    'TABS-root': node('TABS-root', TABS_TYPE, ['TAB-existing', 'TAB-parent']),
    'TAB-existing': node('TAB-existing', TAB_TYPE, [], { text: 'Sales' }),
    'TAB-parent': node('TAB-parent', TAB_TYPE, ['TABS-moved'], {
      text: 'Regions',
    }),
    'TABS-moved': node('TABS-moved', TABS_TYPE, ['TAB-moved', 'TAB-other']),
    'TAB-moved': node('TAB-moved', TAB_TYPE, [], { text: 'Sales' }),
    'TAB-other': node('TAB-other', TAB_TYPE, [], { text: 'Other' }),
  };
  // The moved group lands after the resident tab in layout order.
  const moved = moveInStore(layout, {
    source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
    destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 1 },
    dragging: { id: 'TABS-moved', type: TABS_TYPE },
  });
  expect(getTabUrlNames(moved)['TAB-existing']).toBe('sales');
  expect(getTabUrlNames(moved)['TAB-moved']).toBe('sales-2');
  // The resident claims its derived name first, so nothing needs storing.
  expect(moved['TAB-moved'].meta.urlName).toBeUndefined();
});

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
import { createStore } from 'redux';
import undoableLayoutReducer from './undoableDashboardLayout';
import layoutReducer, {
  recursivelyDeleteChildren,
} from 'src/dashboard/reducers/dashboardLayout';

import {
  UPDATE_COMPONENTS,
  UPDATE_COMPONENTS_PARENTS_LIST,
  DELETE_COMPONENT,
  CREATE_COMPONENT,
  MOVE_COMPONENT,
  CREATE_TOP_LEVEL_TABS,
  DELETE_TOP_LEVEL_TABS,
} from 'src/dashboard/actions/dashboardLayout';

import {
  fillTabUrlNames,
  getTabUrlNames,
  resolveActiveTabs,
} from 'src/dashboard/util/tabUrlNames';

import type { DashboardLayout } from 'src/dashboard/types';

import {
  CHART_TYPE,
  COLUMN_TYPE,
  DASHBOARD_GRID_TYPE,
  DASHBOARD_ROOT_TYPE,
  ROW_TYPE,
  TAB_TYPE,
  TABS_TYPE,
} from 'src/dashboard/util/componentTypes';

import {
  DASHBOARD_ROOT_ID,
  DASHBOARD_GRID_ID,
  NEW_COMPONENTS_SOURCE_ID,
  NEW_TABS_ID,
  NEW_ROW_ID,
} from 'src/dashboard/util/constants';

// Cast reducer to accept partial mock data in tests
const testReducer = layoutReducer as (
  state: any,
  action: any,
) => DashboardLayout;

test('should return initial state for unrecognized actions', () => {
  expect(testReducer(undefined, {})).toEqual({});
});

test('should delete a component, remove its reference in its parent, and recursively all of its children', () => {
  expect(
    testReducer(
      {
        toDelete: {
          id: 'toDelete',
          children: ['child1'],
        },
        child1: {
          id: 'child1',
          children: ['child2'],
        },
        child2: {
          id: 'child2',
          children: [],
        },
        parentId: {
          id: 'parentId',
          type: ROW_TYPE,
          children: ['toDelete', 'anotherId'],
        },
      },
      {
        type: DELETE_COMPONENT,
        payload: { id: 'toDelete', parentId: 'parentId' },
      },
    ),
  ).toEqual({
    parentId: {
      id: 'parentId',
      children: ['anotherId'],
      type: ROW_TYPE,
    },
  });
});

test('should delete a parent if the parent was a row and no longer has children', () => {
  expect(
    testReducer(
      {
        grandparentId: {
          id: 'grandparentId',
          children: ['parentId'],
        },
        parentId: {
          id: 'parentId',
          type: ROW_TYPE,
          children: ['toDelete'],
        },
        toDelete: {
          id: 'toDelete',
          children: ['child1'],
        },
        child1: {
          id: 'child1',
          children: [],
        },
      },
      {
        type: DELETE_COMPONENT,
        payload: { id: 'toDelete', parentId: 'parentId' },
      },
    ),
  ).toEqual({
    grandparentId: {
      id: 'grandparentId',
      children: [],
    },
  });
});

test('should update components', () => {
  expect(
    testReducer(
      {
        update: {
          id: 'update',
          children: [],
        },
        update2: {
          id: 'update2',
          children: [],
        },
        dontUpdate: {
          id: 'dontUpdate',
          something: 'something',
          children: ['abcd'],
        },
      },
      {
        type: UPDATE_COMPONENTS,
        payload: {
          nextComponents: {
            update: {
              id: 'update',
              newField: 'newField',
            },
            update2: {
              id: 'update2',
              newField: 'newField',
            },
          },
        },
      },
    ),
  ).toEqual({
    update: {
      id: 'update',
      newField: 'newField',
    },
    update2: {
      id: 'update2',
      newField: 'newField',
    },
    dontUpdate: {
      id: 'dontUpdate',
      something: 'something',
      children: ['abcd'],
    },
  });
});

test('should move a component', () => {
  const layout = {
    source: {
      id: 'source',
      type: ROW_TYPE,
      children: ['dontMove', 'toMove'],
    },
    destination: {
      id: 'destination',
      type: ROW_TYPE,
      children: ['anotherChild'],
    },
    toMove: {
      id: 'toMove',
      type: CHART_TYPE,
      children: [],
    },
  };

  const dropResult = {
    source: { id: 'source', type: ROW_TYPE, index: 1 },
    destination: { id: 'destination', type: ROW_TYPE, index: 0 },
    dragging: { id: 'toMove', type: CHART_TYPE },
  };

  expect(
    testReducer(layout, {
      type: MOVE_COMPONENT,
      payload: { dropResult },
    }),
  ).toEqual({
    source: {
      id: 'source',
      type: ROW_TYPE,
      children: ['dontMove'],
    },
    destination: {
      id: 'destination',
      type: ROW_TYPE,
      children: ['toMove', 'anotherChild'],
    },
    toMove: {
      id: 'toMove',
      type: CHART_TYPE,
      children: [],
    },
  });
});

test('should not move a component into its own descendant', () => {
  const layout = {
    parent: {
      id: 'parent',
      type: ROW_TYPE,
      children: ['column'],
    },
    column: {
      id: 'column',
      type: COLUMN_TYPE,
      children: ['nestedRow'],
      parents: ['parent'],
    },
    nestedRow: {
      id: 'nestedRow',
      type: ROW_TYPE,
      children: [],
      parents: ['parent', 'column'],
    },
  };

  const dropResult = {
    source: { id: 'parent', type: ROW_TYPE, index: 0 },
    destination: { id: 'nestedRow', type: ROW_TYPE, index: 0 },
    dragging: { id: 'column', type: COLUMN_TYPE },
  };

  expect(
    testReducer(layout, {
      type: MOVE_COMPONENT,
      payload: { dropResult },
    }),
  ).toBe(layout);
});

test('should not move a component into a descendant with stale parents', () => {
  const layout = {
    parent: { id: 'parent', type: ROW_TYPE, children: ['column'] },
    column: { id: 'column', type: COLUMN_TYPE, children: ['nestedRow'] },
    nestedRow: {
      id: 'nestedRow',
      type: ROW_TYPE,
      children: [],
      parents: ['somewhere-else'],
    },
  };

  const dropResult = {
    source: { id: 'parent', type: ROW_TYPE, index: 0 },
    destination: { id: 'nestedRow', type: ROW_TYPE, index: 0 },
    dragging: { id: 'column', type: COLUMN_TYPE },
  };

  expect(
    testReducer(layout, {
      type: MOVE_COMPONENT,
      payload: { dropResult },
    }),
  ).toBe(layout);
});

test('should wrap a moved component in a row if need be', () => {
  const layout = {
    source: {
      id: 'source',
      type: ROW_TYPE,
      children: ['dontMove', 'toMove'],
    },
    destination: {
      id: 'destination',
      type: DASHBOARD_GRID_TYPE,
      children: [],
    },
    toMove: {
      id: 'toMove',
      type: CHART_TYPE,
      children: [],
    },
  };

  const dropResult = {
    source: { id: 'source', type: ROW_TYPE, index: 1 },
    destination: { id: 'destination', type: DASHBOARD_GRID_TYPE, index: 0 },
    dragging: { id: 'toMove', type: CHART_TYPE },
  };

  const result = testReducer(layout, {
    type: MOVE_COMPONENT,
    payload: { dropResult },
  });

  const newRow = Object.values(result).find(
    component =>
      ['source', 'destination', 'toMove'].indexOf(component.id) === -1,
  )!;

  expect(newRow.children[0]).toBe('toMove');
  expect(result.destination.children[0]).toBe(newRow.id);
  expect(Object.keys(result)).toHaveLength(4);
});

test('should add top-level tabs from a new tabs component, moving grid children to new tab', () => {
  const layout = {
    [DASHBOARD_ROOT_ID]: {
      id: DASHBOARD_ROOT_ID,
      children: [DASHBOARD_GRID_ID],
    },
    [DASHBOARD_GRID_ID]: {
      id: DASHBOARD_GRID_ID,
      children: ['child'],
    },
    child: {
      id: 'child',
      children: [],
    },
  };

  const dropResult = {
    source: { id: NEW_COMPONENTS_SOURCE_ID, type: '' },
    destination: {
      id: DASHBOARD_ROOT_ID,
      type: DASHBOARD_ROOT_TYPE,
      index: 0,
    },
    dragging: { id: NEW_TABS_ID, type: TABS_TYPE },
  };

  const result = testReducer(layout, {
    type: CREATE_TOP_LEVEL_TABS,
    payload: { dropResult },
  });

  const tabComponent = Object.values(result).find(
    component => component.type === TAB_TYPE,
  )!;

  const tabsComponent = Object.values(result).find(
    component => component.type === TABS_TYPE,
  )!;

  expect(Object.keys(result)).toHaveLength(5); // initial + Tabs + Tab
  expect(result[DASHBOARD_ROOT_ID].children[0]).toBe(tabsComponent.id);
  expect(result[tabsComponent.id].children[0]).toBe(tabComponent.id);
  expect(result[tabComponent.id].children[0]).toBe('child');
  expect(result[DASHBOARD_GRID_ID].children).toHaveLength(0);
});

test('should add top-level tabs from an existing tabs component, moving grid children to new tab', () => {
  const layout = {
    [DASHBOARD_ROOT_ID]: {
      id: DASHBOARD_ROOT_ID,
      children: [DASHBOARD_GRID_ID],
    },
    [DASHBOARD_GRID_ID]: {
      id: DASHBOARD_GRID_ID,
      children: ['child', 'tabs', 'child2'],
    },
    child: {
      id: 'child',
      children: [],
    },
    child2: {
      id: 'child2',
      children: [],
    },
    tabs: {
      id: 'tabs',
      type: TABS_TYPE,
      children: ['tab'],
    },
    tab: {
      id: 'tab',
      type: TAB_TYPE,
      children: [],
    },
  };

  const dropResult = {
    source: { id: DASHBOARD_GRID_ID, type: DASHBOARD_GRID_TYPE, index: 1 },
    destination: {
      id: DASHBOARD_ROOT_ID,
      type: DASHBOARD_ROOT_TYPE,
      index: 0,
    },
    dragging: { id: 'tabs', type: TABS_TYPE },
  };

  const result = testReducer(layout, {
    type: CREATE_TOP_LEVEL_TABS,
    payload: { dropResult },
  });

  expect(Object.keys(result)).toHaveLength(Object.keys(layout).length);
  expect(result[DASHBOARD_ROOT_ID].children[0]).toBe('tabs');
  expect(result.tabs.children[0]).toBe('tab');
  expect(result.tab.children).toEqual(['child', 'child2']);
  expect(result[DASHBOARD_GRID_ID].children).toHaveLength(0);
});

test('should remove top-level tabs, moving children to the grid', () => {
  const layout = {
    [DASHBOARD_ROOT_ID]: {
      id: DASHBOARD_ROOT_ID,
      children: ['tabs'],
    },
    [DASHBOARD_GRID_ID]: {
      id: DASHBOARD_GRID_ID,
      children: [],
    },
    child: {
      id: 'child',
      children: [],
    },
    child2: {
      id: 'child2',
      children: [],
    },
    tabs: {
      id: 'tabs',
      type: TABS_TYPE,
      children: ['tab'],
    },
    tab: {
      id: 'tab',
      type: TAB_TYPE,
      children: ['child', 'child2'],
    },
  };

  const dropResult = {
    source: { id: DASHBOARD_GRID_ID, type: DASHBOARD_GRID_TYPE, index: 1 },
    destination: {
      id: DASHBOARD_ROOT_ID,
      type: DASHBOARD_ROOT_TYPE,
      index: 0,
    },
    dragging: { id: 'tabs', type: TABS_TYPE },
  };

  const result = testReducer(layout, {
    type: DELETE_TOP_LEVEL_TABS,
    payload: { dropResult },
  });

  expect(result).toEqual({
    [DASHBOARD_ROOT_ID]: {
      id: DASHBOARD_ROOT_ID,
      children: [DASHBOARD_GRID_ID],
    },
    [DASHBOARD_GRID_ID]: {
      id: DASHBOARD_GRID_ID,
      children: ['child', 'child2'],
      parents: [DASHBOARD_ROOT_ID],
    },
    child: {
      id: 'child',
      children: [],
      parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID],
    },
    child2: {
      id: 'child2',
      children: [],
      parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID],
    },
  });
});

test('should create a component', () => {
  const layout = {
    [DASHBOARD_ROOT_ID]: {
      id: DASHBOARD_ROOT_ID,
      children: [DASHBOARD_GRID_ID],
    },
    [DASHBOARD_GRID_ID]: {
      id: DASHBOARD_GRID_ID,
      children: ['child'],
    },
    child: { id: 'child' },
  };

  const dropResult = {
    source: { id: NEW_COMPONENTS_SOURCE_ID, type: '' },
    destination: {
      id: DASHBOARD_GRID_ID,
      type: DASHBOARD_GRID_TYPE,
      index: 1,
    },
    dragging: { id: NEW_ROW_ID, type: ROW_TYPE },
  };

  const result = testReducer(layout, {
    type: CREATE_COMPONENT,
    payload: { dropResult },
  });

  const [, newId] = result[DASHBOARD_GRID_ID].children;
  expect(result[DASHBOARD_GRID_ID].children).toHaveLength(2);
  expect(result[newId].type).toBe(ROW_TYPE);
});

test('should update parents array when creating top-level tabs', () => {
  const layout = {
    [DASHBOARD_ROOT_ID]: {
      id: DASHBOARD_ROOT_ID,
      type: DASHBOARD_ROOT_TYPE,
      children: [DASHBOARD_GRID_ID],
      parents: [],
    },
    [DASHBOARD_GRID_ID]: {
      id: DASHBOARD_GRID_ID,
      type: DASHBOARD_GRID_TYPE,
      children: ['row1'],
      parents: [DASHBOARD_ROOT_ID],
    },
    row1: {
      id: 'row1',
      type: ROW_TYPE,
      children: ['chart1'],
      parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID],
    },
    chart1: {
      id: 'chart1',
      type: CHART_TYPE,
      children: [],
      parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID, 'row1'],
    },
  };

  const dropResult = {
    source: { id: NEW_COMPONENTS_SOURCE_ID, type: '' },
    destination: {
      id: DASHBOARD_ROOT_ID,
      type: DASHBOARD_ROOT_TYPE,
      index: 0,
    },
    dragging: { id: NEW_TABS_ID, type: TABS_TYPE },
  };

  const result = testReducer(layout, {
    type: CREATE_TOP_LEVEL_TABS,
    payload: { dropResult },
  });

  const tabComponent = Object.values(result).find(
    component => component.type === TAB_TYPE,
  )!;

  expect(tabComponent.meta.urlName).toBeUndefined();

  // Verify parents are updated for moved components
  expect(result.row1.parents).toContain(tabComponent.id);
  expect(result.chart1.parents).toContain(tabComponent.id);
});

test('should update parents array when moving a component', () => {
  const layout = {
    [DASHBOARD_ROOT_ID]: {
      id: DASHBOARD_ROOT_ID,
      type: DASHBOARD_ROOT_TYPE,
      children: [DASHBOARD_GRID_ID],
      parents: [],
    },
    [DASHBOARD_GRID_ID]: {
      id: DASHBOARD_GRID_ID,
      type: DASHBOARD_GRID_TYPE,
      children: ['row1', 'row2'],
      parents: [DASHBOARD_ROOT_ID],
    },
    row1: {
      id: 'row1',
      type: ROW_TYPE,
      children: ['chart1'],
      parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID],
    },
    row2: {
      id: 'row2',
      type: ROW_TYPE,
      children: [],
      parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID],
    },
    chart1: {
      id: 'chart1',
      type: CHART_TYPE,
      children: [],
      parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID, 'row1'],
    },
  };

  const dropResult = {
    source: { id: 'row1', type: ROW_TYPE, index: 0 },
    destination: { id: 'row2', type: ROW_TYPE, index: 0 },
    dragging: { id: 'chart1', type: CHART_TYPE },
  };

  const result = testReducer(layout, {
    type: MOVE_COMPONENT,
    payload: { dropResult },
  });

  // Chart should now have row2 as parent instead of row1
  expect(result.chart1.parents).toContain('row2');
  expect(result.chart1.parents).not.toContain('row1');
});

test('recursivelyDeleteChildren should be error proof with bad inputs', () => {
  /*
   ** The recursivelyDeleteChildren function was missing runtime safety checks before operating
   ** on sub properties of object causing runtime errors when a componentId lookup returned and unexpected value
   ** These test are to ensure this function is fault tolerant if provided any bad values while recursively looping
   ** through the data structure of
   */
  const componentId = '123';
  const componentParentId = '456';
  // Testing fault tolerance with intentionally invalid input (array instead of object)
  const nextComponents = [] as unknown as Parameters<
    typeof recursivelyDeleteChildren
  >[2];
  expect(() => {
    recursivelyDeleteChildren(componentId, componentParentId, nextComponents);
  }).not.toThrow();

  expect(() => {
    // Testing fault tolerance with intentionally invalid inputs
    recursivelyDeleteChildren(
      null as unknown as string,
      null as unknown as string,
      null as unknown as Parameters<typeof recursivelyDeleteChildren>[2],
    );
  }).not.toThrow();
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
  const result = testReducer(layout, {
    type: CREATE_COMPONENT,
    payload: {
      dropResult: {
        source: { id: NEW_COMPONENTS_SOURCE_ID, type: '' },
        destination: { id: 'TABS-root', type: TABS_TYPE, index: 1 },
        dragging: { id: 'NEW_TAB', type: TAB_TYPE },
      },
    },
  });
  const [, newTabId] = result['TABS-root'].children;
  expect(result[newTabId].meta.urlName).toBeUndefined();
  const titled = testReducer(result, {
    type: UPDATE_COMPONENTS,
    payload: {
      nextComponents: {
        [newTabId]: {
          ...result[newTabId],
          meta: { ...result[newTabId].meta, text: 'EMEA' },
        },
      },
    },
  });
  expect(getTabUrlNames(titled)[newTabId]).toBe('emea');
  const saved = testReducer(titled, { type: UPDATE_COMPONENTS_PARENTS_LIST });
  expect(saved[newTabId].meta.urlName).toBe('emea');
  expect(titled[newTabId].meta.urlName).toBeUndefined();
  expect(result['TAB-first'].meta.urlName).toBe('sales');
  expect(layout['TAB-first'].meta).toEqual({ text: 'Sales', urlName: 'sales' });
});

test.each([false, true])(
  'moving a tab group does not claim destination history (existing alias: %s)',
  existingAlias => {
    const node = (
      id: string,
      type: string,
      children: string[] = [],
      meta = {},
    ): DashboardLayout[string] => ({ id, type, children, meta });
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
    const moved = testReducer(layout, {
      type: MOVE_COMPONENT,
      payload: {
        dropResult: {
          source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
          destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 0 },
          dragging: { id: 'TABS-moved', type: TABS_TYPE },
        },
      },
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
    const renamed = testReducer(moved, {
      type: UPDATE_COMPONENTS,
      payload: {
        nextComponents: {
          'TAB-existing': {
            ...moved['TAB-existing'],
            meta: {
              text: 'Sales',
              urlName: 'income',
              previousUrlNames: ['sales'],
            },
          },
        },
      },
    });
    expect(resolveActiveTabs(renamed, ['sales']).tabIds).toEqual([
      'TAB-existing',
    ]);
    expect(resolveActiveTabs(moved, ['sales']).tabIds).toEqual([
      'TAB-existing',
    ]);
    fillTabUrlNames(moved);
    expect(moved['TAB-existing'].meta.urlName).toBe(
      existingAlias ? 'income' : 'sales',
    );
    expect(layout['TAB-moved'].meta.urlName).toBe(
      existingAlias ? 'revenue' : 'sales',
    );
  },
);

test('the real store freezes new tab URL names on save before a later title edit', () => {
  const node = (
    id: string,
    type: string,
    children: string[] = [],
    meta = {},
  ): DashboardLayout[string] => ({ id, type, children, meta });
  const layout: DashboardLayout = {
    ROOT_ID: node('ROOT_ID', DASHBOARD_ROOT_TYPE, ['TABS-root']),
    'TABS-root': node('TABS-root', TABS_TYPE, ['TAB-new']),
    'TAB-new': node('TAB-new', TAB_TYPE, [], { text: 'Tab' }),
  };
  const store = createStore(undoableLayoutReducer, {
    past: [],
    present: layout,
    future: [],
  });
  const editTitle = (text: string) =>
    store.dispatch({
      type: UPDATE_COMPONENTS,
      payload: {
        nextComponents: {
          'TAB-new': {
            ...store.getState().present['TAB-new'],
            meta: {
              ...store.getState().present['TAB-new'].meta,
              text,
            },
          },
        },
      },
    });
  editTitle('EMEA');
  store.dispatch({ type: UPDATE_COMPONENTS_PARENTS_LIST });
  expect(store.getState().present['TAB-new'].meta.urlName).toBe('emea');
  editTitle('Europe');
  expect(getTabUrlNames(store.getState().present)['TAB-new']).toBe('emea');
  expect(layout['TAB-new'].meta).toEqual({ text: 'Tab' });
});

test('save-time layout normalization does not add undo steps on repeated saves', () => {
  const store = createStore(undoableLayoutReducer);
  store.dispatch({
    type: 'HYDRATE_DASHBOARD',
    data: {
      dashboardLayout: {
        present: {
          ROOT_ID: {
            id: 'ROOT_ID',
            type: DASHBOARD_ROOT_TYPE,
            children: ['TAB-new'],
            meta: {},
          },
          'TAB-new': {
            id: 'TAB-new',
            type: TAB_TYPE,
            children: [],
            meta: { text: 'EMEA' },
          },
        },
      },
    },
  });
  store.dispatch({ type: UPDATE_COMPONENTS_PARENTS_LIST });
  expect(store.getState().present['TAB-new'].meta.urlName).toBe('emea');
  expect(store.getState().past).toHaveLength(0);
  store.dispatch({ type: UPDATE_COMPONENTS_PARENTS_LIST });
  expect(store.getState().past).toHaveLength(0);
});

test('moving an unsaved tab does not take the derived name of a resident tab', () => {
  const node = (
    id: string,
    type: string,
    children: string[] = [],
    meta = {},
  ): DashboardLayout[string] => ({ id, type, children, meta });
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
  const moved = testReducer(layout, {
    type: MOVE_COMPONENT,
    payload: {
      dropResult: {
        source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
        destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 0 },
        dragging: { id: 'TABS-moved', type: TABS_TYPE },
      },
    },
  });

  expect(getTabUrlNames(moved)['TAB-existing']).toBe('sales');
  expect(getTabUrlNames(moved)['TAB-moved']).toBe('sales-2');
  // A tab whose derived name is free in its new scope stays title-derived.
  expect(moved['TAB-other'].meta.urlName).toBeUndefined();
  expect(moved['TAB-existing'].meta.urlName).toBeUndefined();
  fillTabUrlNames(moved);
  expect(moved['TAB-existing'].meta.urlName).toBe('sales');
  expect(moved['TAB-moved'].meta.urlName).toBe('sales-2');
});

test('moving a group keeps stored names ahead of unsaved siblings', () => {
  const node = (
    id: string,
    type: string,
    children: string[] = [],
    meta = {},
  ): DashboardLayout[string] => ({ id, type, children, meta });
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

  const moved = testReducer(layout, {
    type: MOVE_COMPONENT,
    payload: {
      dropResult: {
        source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
        destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 0 },
        dragging: { id: 'TABS-moved', type: TABS_TYPE },
      },
    },
  });

  expect(moved['TAB-saved'].meta.urlName).toBe('sales');
  expect(getTabUrlNames(moved)['TAB-saved']).toBe('sales');
  expect(getTabUrlNames(moved)['TAB-unsaved']).toBe('sales-2');
  // No resident needed protecting, so the unsaved tab still follows its title.
  expect(moved['TAB-unsaved'].meta.urlName).toBeUndefined();
  const renamed = testReducer(moved, {
    type: UPDATE_COMPONENTS,
    payload: {
      nextComponents: {
        'TAB-unsaved': {
          ...moved['TAB-unsaved'],
          meta: { ...moved['TAB-unsaved'].meta, text: 'Forecast' },
        },
      },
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
  const node = (
    id: string,
    type: string,
    children: string[] = [],
    meta = {},
  ): DashboardLayout[string] => ({ id, type, children, meta });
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

  const moved = testReducer(layout, {
    type: MOVE_COMPONENT,
    payload: {
      dropResult: {
        source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
        destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 0 },
        dragging: { id: 'TABS-moved', type: TABS_TYPE },
      },
    },
  });

  const after = getTabUrlNames(moved);
  expect(after['TAB-first']).toBe(before['TAB-first']);
  expect(after['TAB-second']).toBe(before['TAB-second']);
  expect(after['TAB-moved']).toBe('sales-3');
});

test('an unsaved tab moved ahead of a stored name still follows its title', () => {
  const node = (
    id: string,
    type: string,
    children: string[] = [],
    meta = {},
  ): DashboardLayout[string] => ({ id, type, children, meta });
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
  const moved = testReducer(layout, {
    type: MOVE_COMPONENT,
    payload: {
      dropResult: {
        source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
        destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 0 },
        dragging: { id: 'TABS-moved', type: TABS_TYPE },
      },
    },
  });
  expect(getTabUrlNames(moved)['TAB-existing']).toBe('sales');
  expect(getTabUrlNames(moved)['TAB-moved']).toBe('sales-2');
  expect(moved['TAB-moved'].meta.urlName).toBeUndefined();

  const renamed = testReducer(moved, {
    type: UPDATE_COMPONENTS,
    payload: {
      nextComponents: {
        'TAB-moved': {
          ...moved['TAB-moved'],
          meta: { ...moved['TAB-moved'].meta, text: 'Forecast' },
        },
      },
    },
  });
  expect(getTabUrlNames(renamed)['TAB-moved']).toBe('forecast');
  expect(getTabUrlNames(renamed)['TAB-existing']).toBe('sales');
});

test('an unsaved tab moved after a same-named unsaved tab still follows its title', () => {
  const node = (
    id: string,
    type: string,
    children: string[] = [],
    meta = {},
  ): DashboardLayout[string] => ({ id, type, children, meta });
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
  const moved = testReducer(layout, {
    type: MOVE_COMPONENT,
    payload: {
      dropResult: {
        source: { id: 'TAB-parent', type: TAB_TYPE, index: 0 },
        destination: { id: 'GRID_ID', type: DASHBOARD_GRID_TYPE, index: 1 },
        dragging: { id: 'TABS-moved', type: TABS_TYPE },
      },
    },
  });
  expect(getTabUrlNames(moved)['TAB-existing']).toBe('sales');
  expect(getTabUrlNames(moved)['TAB-moved']).toBe('sales-2');
  // The resident claims its derived name first, so nothing needs storing.
  expect(moved['TAB-moved'].meta.urlName).toBeUndefined();
});

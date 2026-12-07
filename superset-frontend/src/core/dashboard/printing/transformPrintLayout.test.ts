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

import {
  resolveReadingOrder,
  transformPrintLayout,
} from './transformPrintLayout';
import {
  PRINT_CONTRACT_VERSION,
  type CanvasSnapshot,
  type DashboardNode,
  type PrintItem,
  type PrintLayout,
  type PrintSettings,
} from './types';

type NodeFixture = Omit<DashboardNode, 'id'>;

/** A snapshot whose root grid is 24 columns with a 16px gap, like the canvas default. */
function snapshotOf(
  rootChildren: string[],
  nodes: Record<string, NodeFixture>,
): CanvasSnapshot {
  const all: Record<string, DashboardNode> = {
    root: {
      id: 'root',
      type: 'grid',
      layout: { columns: 24, gap: 16 },
      children: rootChildren,
    },
  };
  Object.entries(nodes).forEach(([id, node]) => {
    all[id] = { id, ...node };
  });
  return {
    version: PRINT_CONTRACT_VERSION,
    rootId: 'root',
    nodes: all,
    filters: [],
  };
}

/** 254mm = exactly 960 CSS px of content width and height, no margins. */
const WIDE: PrintSettings = {
  paper: { widthMm: 254, heightMm: 254 },
  orientation: 'portrait',
  marginsMm: { top: 0, right: 0, bottom: 0, left: 0 },
};
const A4_PORTRAIT: PrintSettings = {
  paper: 'A4',
  orientation: 'portrait',
  marginsMm: { top: 10, right: 10, bottom: 10, left: 10 },
};
const A4_LANDSCAPE: PrintSettings = {
  ...A4_PORTRAIT,
  orientation: 'landscape',
};

const rowIds = (layout: PrintLayout): string[][] =>
  layout.rows.map(row => row.items.map(item => item.nodeId));

const rowWidths = (layout: PrintLayout): number[][] =>
  layout.rows.map(row => row.items.map(item => item.widthPx));

const findItem = (layout: PrintLayout, id: string): PrintItem | undefined =>
  layout.rows.flatMap(row => row.items).find(item => item.nodeId === id);

function deepFreeze<T>(value: T): T {
  if (value && typeof value === 'object') {
    Object.values(value).forEach(deepFreeze);
    Object.freeze(value);
  }
  return value;
}

test('reads root-grid children by resolved row, then column, not by children order', () => {
  const snapshot = snapshotOf(['right', 'below', 'left'], {
    right: { type: 'echarts', layout: { col: 13, row: 1, colSpan: 12 } },
    below: { type: 'echarts', layout: { col: 1, row: 2, colSpan: 24 } },
    left: { type: 'echarts', layout: { col: 1, row: 1, colSpan: 12 } },
  });

  const order = resolveReadingOrder(snapshot.nodes.root, snapshot);

  expect(order.map(child => child.node.id)).toEqual(['left', 'right', 'below']);
});

test('auto-placed children resolve around explicit ones before ordering', () => {
  // `auto` comes first in `children`, but the explicit block reserves row 1
  // and pushes it down, exactly as the canvas would draw it.
  const snapshot = snapshotOf(['auto', 'pinned'], {
    auto: { type: 'echarts', layout: { colSpan: 24, rowSpan: 2 } },
    pinned: {
      type: 'echarts',
      layout: { col: 1, row: 1, colSpan: 24, rowSpan: 2 },
    },
  });

  const order = resolveReadingOrder(snapshot.nodes.root, snapshot);

  expect(order.map(child => [child.node.id, child.rect])).toEqual([
    ['pinned', { x: 0, y: 0, w: 24, h: 2 }],
    ['auto', { x: 0, y: 2, w: 24, h: 2 }],
  ]);
});

test('children order breaks ties between blocks that start in the same cell', () => {
  const snapshot = snapshotOf(['b', 'a'], {
    a: { type: 'markdown', layout: { col: 1, row: 1, colSpan: 12 } },
    b: { type: 'markdown', layout: { col: 1, row: 1, colSpan: 12 } },
  });

  const order = resolveReadingOrder(snapshot.nodes.root, snapshot);

  expect(order.map(child => child.node.id)).toEqual(['b', 'a']);
});

test('flow containers keep their authored child order', () => {
  const snapshot = snapshotOf(['c'], {
    c: { type: 'collapsible', children: ['z', 'a', 'm'] },
    z: { type: 'markdown', layout: { col: 9, row: 9 } },
    a: { type: 'markdown' },
    m: { type: 'markdown' },
  });

  const order = resolveReadingOrder(snapshot.nodes.c, snapshot);

  expect(order.map(child => child.node.id)).toEqual(['z', 'a', 'm']);
});

test('keeps half-width charts side by side when they fit', () => {
  const snapshot = snapshotOf(['a', 'b'], {
    a: { type: 'echarts', layout: { colSpan: 12, rowSpan: 8 } },
    b: { type: 'echarts', layout: { colSpan: 12, rowSpan: 8 } },
  });

  const layout = transformPrintLayout(snapshot, WIDE);

  expect(rowIds(layout)).toEqual([['a', 'b']]);
  // (12/24) * (960 + 16) - 16 = 472 each; 472 + 16 + 472 = 960.
  expect(rowWidths(layout)).toEqual([[472, 472]]);
});

test('widens blocks narrower than their readable minimum and wraps what no longer fits', () => {
  const ids = ['a', 'b', 'c', 'd'];
  const snapshot = snapshotOf(
    ids,
    Object.fromEntries(
      ids.map(id => [id, { type: 'echarts', layout: { colSpan: 6 } }]),
    ),
  );

  const layout = transformPrintLayout(snapshot, WIDE);

  // A quarter of 960px is 228px, under a chart's 320px minimum: only two
  // fit per row, and each wrapped row is stretched to the full width.
  expect(rowIds(layout)).toEqual([
    ['a', 'b'],
    ['c', 'd'],
  ]);
  expect(rowWidths(layout)).toEqual([
    [472, 472],
    [472, 472],
  ]);
});

test('a lone block keeps its share of the width rather than stretching', () => {
  const snapshot = snapshotOf(['a'], {
    a: { type: 'echarts', layout: { colSpan: 12 } },
  });

  const layout = transformPrintLayout(snapshot, WIDE);

  expect(rowWidths(layout)).toEqual([[472]]);
});

test('blocks never move between visual rows of the canvas', () => {
  // `low` would fit beside `top` on width alone, but it was drawn below it.
  const snapshot = snapshotOf(['top', 'low'], {
    top: { type: 'echarts', layout: { col: 1, row: 1, colSpan: 8 } },
    low: { type: 'echarts', layout: { col: 9, row: 2, colSpan: 8 } },
  });

  const layout = transformPrintLayout(snapshot, WIDE);

  expect(rowIds(layout)).toEqual([['top'], ['low']]);
});

test('recalculates for a different page without changing the snapshot', () => {
  const snapshot = deepFreeze(
    snapshotOf(['t1', 't2'], {
      t1: { type: 'ag-grid-table', layout: { colSpan: 12 } },
      t2: { type: 'ag-grid-table', layout: { colSpan: 12 } },
    }),
  );
  const before = JSON.stringify(snapshot);

  const portrait = transformPrintLayout(snapshot, A4_PORTRAIT);
  const landscape = transformPrintLayout(snapshot, A4_LANDSCAPE);

  // Two 480px-minimum tables do not fit across 718px, but do across 1046px.
  expect(portrait.area.contentWidthPx).toBe(718);
  expect(rowIds(portrait)).toEqual([['t1'], ['t2']]);
  expect(rowWidths(portrait)).toEqual([[718], [718]]);
  expect(landscape.area.contentWidthPx).toBe(1046);
  expect(rowIds(landscape)).toEqual([['t1', 't2']]);
  expect(JSON.stringify(snapshot)).toBe(before);
});

test('charts get fixed heights from their row span, bounded by the page; text and tables grow', () => {
  const snapshot = snapshotOf(['chart', 'tall', 'tiny', 'text', 'table'], {
    chart: { type: 'echarts', layout: { rowSpan: 8 } },
    tall: { type: 'echarts', layout: { rowSpan: 100 } },
    tiny: { type: 'metric-tile', layout: { rowSpan: 1 } },
    text: { type: 'markdown', layout: { rowSpan: 5 } },
    table: { type: 'ag-grid-table', layout: { rowSpan: 9 } },
  });

  const layout = transformPrintLayout(snapshot, WIDE);

  // 8 rows of 32px with 16px gaps between them: 8 * 48 - 16 = 368px.
  expect(findItem(layout, 'chart')?.height).toEqual({
    policy: 'fixed',
    px: 368,
  });
  expect(findItem(layout, 'tall')?.height).toEqual({
    policy: 'fixed',
    px: 960,
  });
  expect(findItem(layout, 'tiny')?.height).toEqual({
    policy: 'fixed',
    px: 120,
  });
  expect(findItem(layout, 'text')?.height).toEqual({ policy: 'content' });
  expect(findItem(layout, 'table')?.height).toEqual({ policy: 'content' });
});

test('prints every tab in order with its label, each laid out as a flow', () => {
  const snapshot = snapshotOf(['tabs'], {
    tabs: { type: 'tabs', children: ['p1', 'p2'] },
    p1: { type: 'tab', props: { label: 'Overview' }, children: ['m', 'c'] },
    p2: { type: 'tab', children: ['c2'] },
    m: { type: 'markdown' },
    c: { type: 'echarts' },
    c2: { type: 'echarts', layout: { rowSpan: 200 } },
  });

  const tabs = findItem(transformPrintLayout(snapshot, WIDE), 'tabs');

  expect(tabs?.widthPx).toBe(960);
  expect(tabs?.height).toEqual({ policy: 'content' });
  expect(
    tabs?.sections?.map(section => ({
      id: section.nodeId,
      index: section.index,
      label: section.label,
      width: section.widthPx,
      rows: section.rows.map(row => row.items.map(item => item.nodeId)),
    })),
  ).toEqual([
    { id: 'p1', index: 0, label: 'Overview', width: 928, rows: [['m'], ['c']] },
    { id: 'p2', index: 1, label: undefined, width: 928, rows: [['c2']] },
  ]);
  // In a flow, `rowSpan` is already pixels; unset means the flow default.
  const [p1, p2] = tabs?.sections ?? [];
  expect(p1.rows[1].items[0].height).toEqual({ policy: 'fixed', px: 360 });
  expect(p2.rows[0].items[0].height).toEqual({ policy: 'fixed', px: 200 });
});

test('recurses through nested containers, narrowing by each inset', () => {
  const snapshot = snapshotOf(['outer'], {
    outer: {
      type: 'collapsible',
      props: { label: 'More' },
      children: ['tabs'],
    },
    tabs: { type: 'tabs', children: ['pane'] },
    pane: { type: 'tab', props: { label: 'Inner' }, children: ['chart'] },
    chart: { type: 'echarts', layout: { rowSpan: 240 } },
  });

  const outer = findItem(transformPrintLayout(snapshot, WIDE), 'outer');
  const [body] = outer?.sections ?? [];
  const [tabs] = body.rows[0].items;
  const [pane] = tabs.sections ?? [];

  expect(body).toMatchObject({ nodeId: 'outer', label: 'More', widthPx: 928 });
  expect(tabs).toMatchObject({ nodeId: 'tabs', widthPx: 928 });
  expect(pane).toMatchObject({ nodeId: 'pane', label: 'Inner', widthPx: 896 });
  expect(pane.rows[0].items[0]).toMatchObject({
    nodeId: 'chart',
    widthPx: 896,
    height: { policy: 'fixed', px: 240 },
  });
});

test('prints a collapsed collapsible expanded by default, or omits its body on request', () => {
  const snapshot = snapshotOf(['c'], {
    c: { type: 'collapsible', props: { collapsed: true }, children: ['m'] },
    m: { type: 'markdown' },
  });

  const expanded = findItem(transformPrintLayout(snapshot, WIDE), 'c');
  const omitted = findItem(
    transformPrintLayout(snapshot, WIDE, { collapsed: 'omit' }),
    'c',
  );

  expect(expanded?.sections?.[0].rows).toEqual([
    {
      items: [
        {
          nodeId: 'm',
          type: 'markdown',
          widthPx: 928,
          height: { policy: 'content' },
        },
      ],
    },
  ]);
  expect(omitted?.sections).toEqual([]);
});

test('a horizontal filter bar wraps its filters side by side', () => {
  const filters = ['f1', 'f2', 'f3', 'f4', 'f5'];
  const snapshot = snapshotOf(['bar'], {
    bar: { type: 'filter.bar', children: filters },
    ...Object.fromEntries(filters.map(id => [id, { type: 'filter.select' }])),
  });

  const bar = findItem(transformPrintLayout(snapshot, WIDE), 'bar');

  // Four 200px filters plus three gaps fit in 928px; the fifth wraps.
  expect(
    bar?.sections?.[0].rows.map(row => row.items.map(i => i.nodeId)),
  ).toEqual([['f1', 'f2', 'f3', 'f4'], ['f5']]);
});

test('output is plain JSON that round-trips unchanged', () => {
  const snapshot = snapshotOf(['a', 'tabs'], {
    a: { type: 'echarts', layout: { colSpan: 12 } },
    tabs: { type: 'tabs', children: ['p'] },
    p: { type: 'tab', children: [] },
  });

  const layout = transformPrintLayout(snapshot, A4_PORTRAIT);

  expect(JSON.parse(JSON.stringify(layout))).toEqual(layout);
});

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

/**
 * @fileoverview The serializable contract between snapshot capture, print
 * layout derivation, and whoever renders or ships the result (the print
 * view and the PDF endpoint).
 *
 * Everything here is plain JSON-compatible data. A `PrintLayout` refers to
 * widgets by node id only; the widget's type, props and style are read from
 * the `CanvasSnapshot` that always travels alongside it, so configuration
 * exists in exactly one place and cannot drift between the two.
 */

import { transformPrintLayout } from './transformPrintLayout';
import type { CanvasSnapshot } from './types';

const snapshot: CanvasSnapshot = {
  version: 2,
  rootId: 'root',
  nodes: {
    root: { id: 'root', type: 'grid', children: ['group'] },
    group: { id: 'group', type: 'group', children: ['right', 'left'] },
    left: { id: 'left', type: 'markdown' },
    right: { id: 'right', type: 'ag-grid-table' },
  },
  placements: {
    group: { col: 1, row: 1, colSpan: 24, rowSpan: 10 },
    left: { col: 1, row: 1, colSpan: 12, rowSpan: 5 },
    right: { col: 13, row: 1, colSpan: 12, rowSpan: 5 },
  },
  gridColumns: { group: 24 },
  colors: { labelColors: {} },
  filters: [],
};

test('uses server-resolved reading order inside a nested grid', () => {
  const original = JSON.stringify(snapshot);
  const layout = transformPrintLayout(snapshot, {
    paper: 'A4',
    orientation: 'portrait',
    marginsMm: { top: 10, left: 10, bottom: 10, right: 10 },
  });
  const rows = layout.rows[0].items[0].sections?.[0].rows;
  expect(rows?.map(row => row.items.map(item => item.nodeId))).toEqual([
    ['left'],
    ['right'],
  ]);
  expect(JSON.stringify(snapshot)).toBe(original);
});

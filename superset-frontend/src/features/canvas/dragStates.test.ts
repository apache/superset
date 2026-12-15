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
  type Aim,
  changesAnything,
  chooseDrop,
  type Drop,
  enumerate,
  type GridState,
  resolve,
  select,
  type Settled,
} from './dragStates';
import type { GridPlacement } from './types';

/**
 * A grid whose children are all explicitly placed, so the layouts and the
 * placements are the same thing: these cases are about which drop is chosen,
 * not about resolution, which `resolveGrid.test.ts` pins against the server.
 */
const grid = (placements: Record<string, GridPlacement>): GridState => ({
  childIds: Object.keys(placements),
  layouts: placements,
  placements,
  columns: 24,
});

// A 24-column canvas 1000px wide with 16px gaps: a column is 42px across and
// a row is 56px tall. Deliberately unequal, which is what the pixel weighting
// in `aimDistance` exists for.
const COL_PITCH = 632 / 24 + 16;
const ROW_PITCH = 56;

const aimAt = (col: number, row: number): Aim => ({
  col,
  row,
  colPitch: COL_PITCH,
  rowPitch: ROW_PITCH,
});

const cell = (col: number, row: number): GridPlacement => ({
  col,
  row,
  colSpan: 4,
  rowSpan: 1,
});

/** Two full-width widgets stacked, the second directly under the first. */
const stacked = grid({
  a: { col: 1, row: 1, colSpan: 24, rowSpan: 4 },
  b: { col: 1, row: 5, colSpan: 24, rowSpan: 4 },
});

const kindsOf = (drops: Drop[]) => drops.map(drop => drop.kind);
const targetsOf = (drops: Drop[]) =>
  drops.map(drop => `${drop.target.col},${drop.target.row}`);

test('a drop is read as the cell it snapped to and the four beside it', () => {
  // Clear of everything, so this is only about the cells on offer. None of
  // the four can win on distance -- the snapped one is nearest by
  // construction -- but they keep the cell the pointer has just left on the
  // table for stickiness to hold.
  const drops = enumerate(stacked, 'a', 'move', {
    col: 7,
    row: 20,
    colSpan: 6,
    rowSpan: 2,
  });

  expect(kindsOf(drops)).toEqual(['place', 'place', 'place', 'place', 'place']);
  expect(targetsOf(drops)).toEqual(['7,20', '6,20', '8,20', '7,19', '7,21']);
});

test('a neighbour the gesture could not have reached is not offered twice', () => {
  // A full-width widget cannot move sideways at all, so both neighbours
  // across clamp back onto the snapped cell and fall away.
  const drops = enumerate(stacked, 'a', 'move', {
    col: 1,
    row: 20,
    colSpan: 24,
    rowSpan: 4,
  });

  expect(targetsOf(drops)).toEqual(['1,20', '1,19', '1,21']);
});

test('a drag is never read as leaving the widget where it was', () => {
  // Staying put used to be offered as a reading, and it won whenever the grid
  // pushed a contested drop far enough -- so a drag of several rows ended
  // with the widget back home and nothing written at all. Whether a drop is
  // worth writing is a separate question, asked by `changesAnything`.
  const drops = enumerate(stacked, 'a', 'move', stacked.placements.a);

  expect(kindsOf(drops)).not.toContain('stay');
});

test('nor is a resize offered a span beside the one it asked for', () => {
  // The widget itself takes the previewed span under the hand, so a span
  // other than the one the pointer asked for would have the widget disagree
  // with the pointer while the user watched it.
  const drops = enumerate(stacked, 'a', 'resize', {
    col: 1,
    row: 1,
    colSpan: 12,
    rowSpan: 4,
  });

  expect(drops).toHaveLength(1);
});

test('the snapped cell wins on an empty row, neighbours or no neighbours', () => {
  // `snap` is by definition the cell nearest the hand, so where nothing is in
  // the way no neighbour can be nearer -- which is why offering them changes
  // nothing about an ordinary drag.
  const chosen = chooseDrop(
    stacked,
    'a',
    'move',
    { col: 1, row: 20, colSpan: 24, rowSpan: 4 },
    aimAt(1, 20.2),
  );

  expect(chosen?.drop.target.row).toBe(20);
});

/** One widget alone, so a drop resolves to exactly the cell it asked for. */
const alone = grid({ a: cell(1, 1) });

const settledAt = (id: string, target: GridPlacement): Settled =>
  resolve(alone, 'a', { id, kind: 'place', target });

const near = settledAt('near', cell(5, 1));
const far = settledAt('far', cell(6, 1));

test('a reading is measured where the grid actually leaves the widget', () => {
  expect(select([near, far], aimAt(5.2, 1))?.drop.id).toBe('near');
  expect(select([near, far], aimAt(5.9, 1))?.drop.id).toBe('far');
});

test('a column and a row are compared in pixels, not in cells', () => {
  // One column out against one row out. In bare grid units they tie; in
  // pixels the row is half as far again, because a canvas row is taller than
  // a column is wide. Scoring in cells would make vertical aim count for more
  // than horizontal for no reason anyone chose.
  //
  // A stub holds the first cell, so the row below it is really a row below:
  // on an empty grid the lower reading would close up to row 1 and tie.
  const held = grid({ stub: cell(1, 1), a: cell(5, 1) });
  const sideways = resolve(held, 'a', {
    id: 'sideways',
    kind: 'place',
    target: cell(2, 1),
  });
  const downwards = resolve(held, 'a', {
    id: 'downwards',
    kind: 'place',
    target: cell(1, 2),
  });

  expect(select([sideways, downwards], aimAt(1, 1))?.drop.id).toBe('sideways');
});

test('the reading in hand keeps it while a nearer one is only just nearer', () => {
  // The pointer has crossed the boundary, but by less than a quarter of a
  // cell -- so the cell on the far side is now the nearer reading, and
  // nothing in hand would take it. Flipping back and forth over a boundary on
  // every pixel of hand tremor is what stickiness exists to stop.
  const aim = aimAt(5.4, 1);

  expect(select([near, far], aim)?.drop.id).toBe('near');
  expect(select([near, far], aim, 'far')?.drop.id).toBe('far');
});

test('and loses it once the pointer has clearly moved on', () => {
  // Past a quarter of a cell, which is half the distance between the two
  // readings: hysteresis that size cannot survive to the next boundary.
  expect(select([near, far], aimAt(5.1, 1), 'far')?.drop.id).toBe('near');
});

test('a reading that holds nothing in hand is unaffected by stickiness', () => {
  expect(select([near, far], aimAt(5.2, 1), 'gone')?.drop.id).toBe('near');
});

test('nothing is worth writing when the widget ends where it began', () => {
  const origin = stacked.placements.a;
  const chosen = chooseDrop(stacked, 'a', 'move', origin, aimAt(1, 1));

  expect(chosen).toBeDefined();
  expect(changesAnything(chosen as Settled, origin, origin)).toBe(false);
});

test('nor when it ends where it already sits, having been moved under the hand', () => {
  // A write landing mid-gesture -- a sibling's drop, or another editor --
  // moves the widget out from under the pointer. A gesture that then happens
  // to land on where it now sits has nothing to say.
  const origin = { col: 1, row: 1, colSpan: 24, rowSpan: 4 };
  const current = { col: 1, row: 5, colSpan: 24, rowSpan: 4 };
  const chosen = chooseDrop(stacked, 'a', 'move', current, aimAt(1, 5));

  expect(changesAnything(chosen as Settled, origin, current)).toBe(false);
});

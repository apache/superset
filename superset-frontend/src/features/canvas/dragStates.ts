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
 * @fileoverview What a drag could mean, as states to choose between.
 *
 * A gesture has more than one reading: the cell the pointer rounds to, and
 * the cells either side of it, which a hand resting on a boundary is as near
 * to. Deciding between them by rounding alone flipped the whole grid back and
 * forth on a pixel of tremor, and deciding differently in the preview and on
 * release meant what landed was not what was shown.
 *
 * So the decision is made in one place. `chooseDrop` lists the readings a
 * drop could have, settles the grid for each by the rules the server applies,
 * and picks the one that leaves the dragged widget closest to where the
 * pointer is holding it. The preview calls it and the release calls it, with
 * the same inputs, so what lands is what was shown.
 *
 * A drop onto another widget is not a trade of places. It pushes that widget
 * down, or -- dragged down past it -- goes below it, and the grid closes up:
 * see `insertIndex`. That is what every grid editor does, and a second
 * reading that moved the neighbour somewhere else made the grid flip between
 * two layouts as the pointer crossed it.
 *
 * After "Declarative Dragging" (Horowitz, Blinn and Heer, UIST 2026), which
 * names the shape: enumerate the model states a gesture can reach, render
 * each, read the dragged element's position out of each, choose by distance.
 * A state of ours is four integers per widget rather than a rendered scene,
 * so settling one costs a grid resolve instead of a React commit -- which is
 * why we can afford to settle every candidate on every pointer move, and why
 * none of this needs a DOM to test.
 */

import { type GridDelta, movedPlacement, samePlacement } from './gridGeometry';
import { previewGrid } from './resolveGrid';
import type {
  GestureKind,
  GridLayout,
  GridPlacement,
  SpanConstraints,
} from './types';

/** The grid a drop happens on, as the rules need to see it. */
export interface GridState {
  childIds: string[];
  /** Each child's *stored* layout, which is what the server resolves from. */
  layouts: Record<string, GridLayout>;
  /** Where each child sits as things stand. */
  placements: Record<string, GridPlacement>;
  columns: number;
  /** Span limits by node, so a drop into a row clamps as the server does. */
  constraints?: Record<string, SpanConstraints>;
}

export type DropKind = 'place';

/** One reading of where a gesture is trying to put a widget. */
export interface Drop {
  /**
   * The reading's identity: its kind and the cell it asks for. The cell is
   * part of it because that is what two readings either side of a boundary
   * differ by, and holding on to one of them across a pointer move is
   * exactly what stickiness does -- see `select`.
   */
  id: string;
  kind: DropKind;
  /** The rectangle this reading asks the dragged widget to take. */
  target: GridPlacement;
}

/** A reading with the grid settled around it. */
export interface Settled {
  drop: Drop;
  /** Where every child of the grid sits if this drop happens. */
  placements: Record<string, GridPlacement>;
  /** Where the dragged widget itself ends up, which is what is scored. */
  rect: GridPlacement;
}

/**
 * Where the dragged widget is actually being held, in grid units but
 * unrounded, plus how large a unit is in pixels.
 *
 * The fraction is the whole point: it is what lets two readings a cell apart
 * be told apart *after* the grid has settled around each, rather than by
 * rounding the pointer first and settling only the winner. The pitches are
 * carried so a column and a row compare in pixels -- a canvas column is a
 * third the height of a row, and scoring in bare grid units would make
 * vertical aim count for three times as much as horizontal.
 */
export interface Aim {
  col: number;
  row: number;
  colPitch: number;
  rowPitch: number;
}

/** Rounding noise, well below the pixel a difference would show up as. */
const EPSILON = 1e-6;

/**
 * How far a settled reading leaves the widget from where it is held.
 *
 * Measured at the widget's own top-left corner rather than at the pointer:
 * the grab offset inside the widget is already what the gesture preserves
 * (`placementAt`), so corner-to-corner is the distance the user is actually
 * steering, and it needs no knowledge of where in the widget they took hold.
 */
export const aimDistance = (rect: GridPlacement, aim: Aim): number =>
  Math.hypot(
    (rect.col - aim.col) * aim.colPitch,
    (rect.row - aim.row) * aim.rowPitch,
  );

/** A reading's identity: what it is and where. */
const identify = (kind: DropKind, target: GridPlacement): string =>
  [kind, target.col, target.row, target.colSpan, target.rowSpan].join(':');

/** The cells a drop could snap to: the nearest one, and the four beside it. */
const NEARBY: GridDelta[] = [
  { cols: 0, rows: 0 },
  { cols: -1, rows: 0 },
  { cols: 1, rows: 0 },
  { cols: 0, rows: -1 },
  { cols: 0, rows: 1 },
];

/**
 * Every reading a drop of `nodeId` at `snap` could have.
 *
 * Staying put is deliberately not among them. It looks like the tidy way to
 * express a gesture that means nothing, but as a reading competing on
 * distance it wins whenever the grid pushes a contested drop far enough --
 * and then a drag of several rows ends with the widget back where it started
 * and nothing written, which is the one outcome a user cannot tell from a bug
 * (a thousandth of random drags, measured). Whether a drop is worth writing
 * is a separate question, asked afterwards by `changesAnything`.
 *
 * A move also offers the four cells next to the one it snapped to.
 *
 * The neighbouring cells never win on distance -- `snap` is by definition the
 * cell nearest the hand, and measuring forty thousand random drags they were
 * chosen exactly none of the time. They are here so that the cell the pointer
 * has just left is still among the readings on offer, which is the thing
 * stickiness holds on to when a hand rests on a boundary; see `select`.
 *
 * A resize is offered no neighbours, and not as an oversight: the widget
 * itself takes the previewed span under the hand rather than an outline doing
 * it (see `CanvasGridSurface`), so choosing a span other than the one the
 * pointer asked for would make the widget disagree with the pointer while
 * the user watched.
 *
 * Deliberately short, at most five. The paper's own study found enumerating
 * states the hardest part of this style, and an unbounded set is a
 * performance problem besides; everything here is a reading a user could
 * name.
 */
export function enumerate(
  grid: GridState,
  nodeId: string,
  kind: GestureKind,
  snap: GridPlacement,
): Drop[] {
  const drops: Drop[] = [];

  // Clamped the way the gesture itself clamps, so a neighbour can only ever
  // be a cell the drag could have reached: at column 1 the one to the left is
  // column 1 again, and dedupes away.
  const cells = kind === 'move' ? NEARBY : [NEARBY[0]];
  cells.forEach(delta => {
    const target = movedPlacement(snap, delta, grid.columns);
    const id = identify('place', target);
    if (!drops.some(drop => drop.id === id)) {
      drops.push({ id, kind: 'place', target });
    }
  });
  return drops;
}

/**
 * Where the grid settles if `drop` happens.
 *
 * The rules are the server's, mirrored (`resolveGrid.ts`), so this is the
 * state the write produces rather than a guess at it.
 */
export function resolve(grid: GridState, nodeId: string, drop: Drop): Settled {
  const { childIds, layouts, placements, columns, constraints } = grid;
  const settled = previewGrid(
    childIds,
    layouts,
    placements,
    nodeId,
    drop.target,
    columns,
    constraints,
  );
  return { drop, placements: settled, rect: settled[nodeId] ?? drop.target };
}

/** Every reading a drop could have, each with the grid settled around it. */
export function candidates(
  grid: GridState,
  nodeId: string,
  kind: GestureKind,
  snap: GridPlacement,
): Settled[] {
  return enumerate(grid, nodeId, kind, snap).map(drop =>
    resolve(grid, nodeId, drop),
  );
}

/**
 * The reading that leaves the dragged widget nearest where it is held.
 *
 * Arithmetic over readings already settled, so this can run on every pointer
 * move while the settling -- which only changes when the pointer crosses into
 * another cell -- does not have to.
 *
 * `held` is the reading chosen a moment ago, if any. Two readings a cell
 * apart swap places as nearest exactly halfway between them, so a hand
 * resting there would flip the whole grid back and forth on a pixel of
 * tremor; `held` keeps its place while it stays within a quarter of a cell of
 * the best. A quarter because the gap between two readings' distances closes
 * at twice the speed the pointer moves, so a quarter-cell margin holds on for
 * an eighth of a cell past the boundary -- nowhere near the next one, which
 * is what keeps stickiness able to delay a decision but never to outvote one.
 */
export function select(
  settled: Settled[],
  aim: Aim,
  held?: string,
): Settled | undefined {
  let best: { settled: Settled; distance: number } | undefined;
  let holding: { settled: Settled; distance: number } | undefined;

  settled.forEach(candidate => {
    const distance = aimDistance(candidate.rect, aim);
    if (candidate.drop.id === held) holding = { settled: candidate, distance };
    if (!best || distance < best.distance - EPSILON) {
      best = { settled: candidate, distance };
    }
  });

  if (!best) return undefined;
  // Only against a reading that would put the widget somewhere else:
  // stickiness is there to stop a *position* flickering.
  const margin = 0.25 * Math.min(aim.colPitch, aim.rowPitch);
  if (
    holding &&
    !samePlacement(holding.settled.rect, best.settled.rect) &&
    holding.distance <= best.distance + margin
  ) {
    return holding.settled;
  }
  return best.settled;
}

/**
 * What a drop of `nodeId` at `snap` means, and where it leaves the grid.
 *
 * The one entry point: both the preview and the release go through here, and
 * the preview is therefore the write's own answer rather than a second
 * opinion about it.
 */
export function chooseDrop(
  grid: GridState,
  nodeId: string,
  kind: GestureKind,
  snap: GridPlacement,
  aim: Aim,
  held?: string,
): Settled | undefined {
  return select(candidates(grid, nodeId, kind, snap), aim, held);
}

/** Whether a settled reading would change anything, and so is worth writing. */
export const changesAnything = (
  settled: Settled,
  origin: GridPlacement,
  current: GridPlacement,
): boolean =>
  !samePlacement(settled.drop.target, origin) &&
  !samePlacement(settled.drop.target, current);

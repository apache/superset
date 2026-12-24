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
 * @fileoverview How a grid moves while it is being edited.
 *
 * A drag re-solves the grid on every move, so the neighbours of a dragged
 * widget change cells under the pointer. Changing a cell is instant: the
 * widget vanishes from one and appears in the other, which reads as the
 * layout breaking rather than making room. `useFlip` turns each such jump
 * into a slide, by the FLIP method -- measure where everything was, let the
 * browser lay it out where it now is, translate each back to where it was
 * and let a transition carry it home. The layout itself never moves, only
 * the paint, so nothing here feeds back into where a drag is measured.
 */

import { RefObject, useLayoutEffect, useRef } from 'react';

/** A layout box relative to the grid, translation excluded. */
interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

/**
 * The offset in a computed `translate`, e.g. `12px -7.5px`, or `none`. The
 * individual property is used rather than `transform` so the lift's `scale`
 * applies to the widget alone instead of multiplying its translation.
 */
export function translationOf(translate: string): { x: number; y: number } {
  const match = /^(-?[\d.]+)px(?:\s+(-?[\d.]+)px)?(?:\s+-?[\d.]+px)?$/.exec(
    translate.trim(),
  );
  if (!match) return { x: 0, y: 0 };
  return {
    x: Number(match[1]),
    y: match[2] === undefined ? 0 : Number(match[2]),
  };
}

/**
 * How much to translate an element so it is drawn where it was, when its
 * layout box has moved from `was` to `is` and it was being drawn `shifted`
 * from `was`. Nothing when it is already where it was drawn.
 */
export function flipDelta(
  was: Box,
  is: Box,
  shifted: { x: number; y: number },
): { x: number; y: number } | undefined {
  const x = was.left + shifted.x - is.left;
  const y = was.top + shifted.y - is.top;
  return x === 0 && y === 0 ? undefined : { x, y };
}

const layoutBox = (element: HTMLElement): Box => ({
  left: element.offsetLeft,
  top: element.offsetTop,
  width: element.offsetWidth,
  height: element.offsetHeight,
});

/**
 * Slides every `[data-flip-id]` child of `grid` from where it was drawn to
 * where it is now laid out, each time the grid renders.
 *
 * `carried` names a child the pointer is carrying, which is left alone: it is
 * drawn where the hand is, not where its cell is. `carriedShift` is how far
 * from its cell it was drawn on the previous render, so that when it is let
 * go it slides home from the hand rather than appearing in its cell.
 *
 * Where a child *was drawn* is its previous layout box plus whatever
 * translation it carried -- a slide still in flight is picked up from where
 * it has got to rather than restarted from its origin, so a layout that
 * changes mid-slide bends the motion instead of snapping it.
 *
 * Runs on every render on purpose. The alternative, listing the placements as
 * dependencies, would miss a change in the grid's width, which moves every
 * box without changing a placement; comparing boxes is cheap and exact.
 */
export function useFlip(
  grid: RefObject<HTMLElement | null>,
  /**
   * Whether a gesture is running. Only then does a change of cell slide:
   * the page resizing, a tab opening or a draft poll landing move boxes too,
   * and easing after every one of those would read as the canvas drifting.
   */
  active: boolean,
  carried: string | undefined,
  carriedShift: { x: number; y: number } | undefined,
  /**
   * The `transition` a slide runs under, e.g. `translate 0.2s ease-out`. It
   * stays on the element afterwards, so it should also carry whatever the
   * stylesheet transitions, which it overrides.
   */
  transition: string,
) {
  const boxes = useRef(new Map<string, Box>());
  const lastShift = useRef<{ id: string; x: number; y: number }>(undefined);

  useLayoutEffect(() => {
    const root = grid.current;
    if (!root) return;
    const seen = new Set<string>();
    const settled = lastShift.current;
    root
      .querySelectorAll<HTMLElement>(':scope > [data-flip-id]')
      .forEach(element => {
        const id = element.dataset.flipId as string;
        seen.add(id);
        const now = layoutBox(element);
        const was = boxes.current.get(id);
        boxes.current.set(id, now);
        // Not laid out: a pane of a tab that is not open measures as nothing,
        // and opening it would otherwise slide everything in from the corner.
        if (now.width === 0 || now.height === 0) return;
        if (id === carried) {
          // In the hand: drawn by its own style, with nothing left over from
          // a slide, which would otherwise ease it after the pointer.
          element.style.transition = '';
          element.style.translate = '';
          return;
        }
        if (!was || was.width === 0 || was.height === 0) return;
        if (!active && !(settled && settled.id === id)) return;
        // Still in the same cell: a slide already running is left to finish.
        // A drag renders on every pointer move, and restarting a slide from
        // wherever it has got to on each of them would never let it arrive.
        if (
          was.left === now.left &&
          was.top === now.top &&
          was.width === now.width &&
          was.height === now.height &&
          !(settled && settled.id === id)
        ) {
          return;
        }
        // Where it is drawn now: mid-slide, or where the hand left it.
        const shifted =
          settled && settled.id === id
            ? { x: settled.x, y: settled.y }
            : translationOf(getComputedStyle(element).translate);
        // A box that changed size as well as place is a resize under the
        // hand, which should track the hand rather than ease after it.
        if (was.width !== now.width || was.height !== now.height) {
          element.style.transition = '';
          element.style.translate = '';
          return;
        }
        const delta = flipDelta(was, now, shifted);
        if (!delta) return;
        element.style.transition = 'none';
        element.style.translate = `${delta.x}px ${delta.y}px`;
        // Flush, so the transition below starts from the translated spot.
        element.getBoundingClientRect();
        element.style.transition = transition;
        element.style.translate = '';
      });
    boxes.current.forEach((_box, id) => {
      if (!seen.has(id)) boxes.current.delete(id);
    });
    lastShift.current =
      carried && carriedShift
        ? { id: carried, x: carriedShift.x, y: carriedShift.y }
        : undefined;
  });
}

/**
 * Pixels to scroll this frame for a pointer at `position` inside a scroller
 * that runs from `start` to `end`: nothing until the pointer is within
 * `margin` of an edge, then faster the nearer it gets, up to `max`. Negative
 * scrolls towards `start`.
 */
export function autoScrollStep(
  position: number,
  start: number,
  end: number,
  margin: number,
  max: number,
): number {
  if (margin <= 0) return 0;
  const fromStart = position - start;
  const fromEnd = end - position;
  if (fromStart < margin) {
    return -Math.ceil(((margin - Math.max(fromStart, 0)) / margin) * max);
  }
  if (fromEnd < margin) {
    return Math.ceil(((margin - Math.max(fromEnd, 0)) / margin) * max);
  }
  return 0;
}

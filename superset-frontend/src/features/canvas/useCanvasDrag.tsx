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
 * @fileoverview Drag state shared by every grid on a canvas.
 *
 * A canvas is a tree of grids: the root, and one inside each container. Each
 * renders its own children and owns its own gestures, which is enough while a
 * widget stays where it started. Dragging one *out* of its container is a
 * conversation between two of them -- the grid that holds the widget, and the
 * grid under the pointer -- so the little they need to say to each other
 * lives here rather than in either.
 *
 * Grids register themselves so a drag can find which one the pointer is over,
 * and the grid that owns a gesture publishes where the widget would land. The
 * destination reads that to show the drop, and to reflow as though the widget
 * had already arrived.
 */

import {
  createContext,
  ReactNode,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
} from 'react';
import type { GridLayout, GridPlacement } from './types';

/** What a grid tells the others about itself. */
export interface RegisteredGrid {
  /** The container whose children this grid lays out; the root grid's id. */
  parentId: string;
  element: HTMLElement;
  /**
   * The box a pointer is tested against, which is the container's whole
   * widget box rather than this grid's own.
   *
   * A grid is only as tall as the rows its children fill. A container is as
   * tall as it was placed -- a group of ten rows holding four rows of tiles
   * has six rows of empty space below them that is plainly still inside the
   * group. Testing the grid's box would hand that space to the grid above,
   * and a widget dragged down through it would be thrown out of the group it
   * is visibly still in.
   */
  bounds: HTMLElement;
  columns: number;
  gap: number;
  rowUnit: number;
  /** Lays its children out one under another, each across every column. */
  stacked?: boolean;
  /** How deeply nested, for picking the innermost grid under a pointer. */
  depth: number;
  /**
   * This grid's children and their stored layouts, read when a drag needs
   * them. A function rather than the values: they change on every render,
   * and re-registering that often would be noise.
   */
  snapshot: () => { childIds: string[]; layouts: Record<string, GridLayout> };
}

/**
 * A grid found under a point, with the box it was found by.
 *
 * The box comes back with it so a drop is placed against the same geometry it
 * was detected against. Reading the element's own rect instead would mix the
 * two while a drag is pinning positions, and a grid that has shifted would be
 * detected where it was and filled where it now is.
 */
export interface GridHit {
  grid: RegisteredGrid;
  left: number;
  top: number;
  width: number;
}

/** Where a widget being dragged would land, once it is over another grid. */
export interface Landing {
  nodeId: string;
  /** The grid it would land in, which is not the one it started in. */
  parentId: string;
  placement: GridPlacement;
  /** Its position in the destination's reading order. */
  index: number;
}

export interface CanvasDrag {
  /** Registers a grid for as long as it is mounted. */
  register: (grid: RegisteredGrid) => () => void;
  /**
   * Pins where every grid is, for the length of a gesture.
   *
   * A drop target that moves cannot be aimed at. The grid a widget starts in
   * reflows as the drag previews it, and a container in that grid is pushed
   * along with everything else -- out from under the pointer, before the
   * pointer can be found to be over it. The drag then never notices the
   * container, so it keeps previewing the widget beside it, so the container
   * stays out of reach. Pinned at the positions they held when the drag
   * began, the targets stay where the user aimed.
   */
  freeze: () => void;
  /**
   * Says a gesture has become a drag, which is a later moment than `freeze`.
   *
   * Boxes are pinned at the press, because a press is the last instant the
   * targets are where the user aimed. Whether the press is a drag at all is
   * not known until it travels: a press on a widget's body is a click until
   * it passes the threshold. Reporting a drag from the press instead would
   * flash every widget's edges, and open every container's clipping, on a
   * plain click.
   */
  arm: () => void;
  /** Lets the grids move again. */
  release: () => void;
  /**
   * Whether a drag is running anywhere on the canvas, so every widget can
   * show its edges while one is: a drop target you cannot see is one you
   * cannot aim at, and waiting until the pointer is near a widget tells you
   * where it is only once you are already there.
   */
  dragging: boolean;
  /**
   * The innermost grid under a point, if any; pinned positions while frozen.
   *
   * `inside` names a node whose own grid, and every grid nested in it, is
   * skipped: a container dragged across its own footprint is otherwise found
   * to be over itself, and would be asked to become its own child.
   */
  gridAt: (
    clientX: number,
    clientY: number,
    inside?: string,
  ) => GridHit | undefined;
  /**
   * Whether a point is still over the canvas: within the root grid, with a
   * row's slack around it, and anywhere below it, since the grid grows
   * downward. Only the part scrolled into view counts: the grid's box runs on
   * behind the navbar once the page scrolls. A widget released elsewhere -- over the navbar, a side panel --
   * is not dropped; the gesture is abandoned.
   */
  insideCanvas: (clientX: number, clientY: number) => boolean;
  /** Where the live drag would land, when that is another grid. */
  landing?: Landing;
  setLanding: (landing?: Landing) => void;
  /**
   * Rows a container needs while a gesture inside it is running, by container
   * node id.
   *
   * A container is grown to fit what it holds, but only once the write lands:
   * the grown height is read from the stored layouts, which a gesture has not
   * reached yet. So a widget resized inside a group pushed its siblings past
   * the group's bottom edge, where -- a container not clipping mid-gesture --
   * they were drawn over whatever came next, until the drop put it right.
   *
   * The grid holding the gesture is the only one that knows how much room it
   * has come to need, and the grid that draws its container is a different
   * one; this is how the first tells the second.
   */
  extents: Record<string, number>;
  setExtent: (parentId: string, rows?: number) => void;
}

/**
 * The nearest ancestor that scrolls `element` vertically, or the window.
 *
 * The canvas does not necessarily scroll the window: with the chat panel
 * open the shell is locked and the content scrolls inside it.
 */
export const scrollerOf = (element: HTMLElement): HTMLElement | Window => {
  for (let el = element.parentElement; el; el = el.parentElement) {
    const { overflowY } = getComputedStyle(el);
    if (
      (overflowY === 'auto' || overflowY === 'scroll') &&
      el.scrollHeight > el.clientHeight
    ) {
      return el;
    }
  }
  return window;
};

const NOT_DRAGGING: CanvasDrag = {
  register: () => () => {},
  freeze: () => {},
  arm: () => {},
  release: () => {},
  dragging: false,
  gridAt: () => undefined,
  insideCanvas: () => true,
  setLanding: () => {},
  extents: {},
  setExtent: () => {},
};

/** A grid's box relative to the root grid's corner, which does not reflow. */
interface PinnedBox {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

/** Both of a grid's boxes: what a pointer is tested against, and where the
 * grid itself begins, which is what a placement is measured from. */
interface PinnedGrid {
  hit: PinnedBox;
  frame: PinnedBox;
}

const CanvasDragContext = createContext<CanvasDrag>(NOT_DRAGGING);

/** The shared drag state, or an inert stand-in outside a canvas. */
export const useCanvasDrag = () => useContext(CanvasDragContext);

export function CanvasDragProvider({ children }: { children: ReactNode }) {
  // A ref, not state: registering must not re-render every grid, and the
  // registry is only ever read during a gesture.
  const grids = useRef(new Map<string, RegisteredGrid>());
  const [landing, setLandingState] = useState<Landing>();
  // Set on every pointer move; a new object for the same spot would
  // re-render every grid on the canvas for nothing.
  const setLanding = useCallback((next?: Landing) => {
    setLandingState(previous =>
      previous === next ||
      (previous && next && JSON.stringify(previous) === JSON.stringify(next))
        ? previous
        : next,
    );
  }, []);
  const [extents, setExtents] = useState<Record<string, number>>({});

  const setExtent = useCallback((parentId: string, rows?: number) => {
    setExtents(current => {
      if (current[parentId] === rows) return current;
      if (rows === undefined) {
        if (!(parentId in current)) return current;
        const rest = { ...current };
        delete rest[parentId];
        return rest;
      }
      return { ...current, [parentId]: rows };
    });
  }, []);

  const register = useCallback((grid: RegisteredGrid) => {
    grids.current.set(grid.parentId, grid);
    return () => {
      // Only if it is still ours: a remount registers the new one first.
      if (grids.current.get(grid.parentId) === grid) {
        grids.current.delete(grid.parentId);
      }
    };
  }, []);

  // Pinned relative to the root grid rather than to the viewport, so the
  // positions survive the page scrolling under a drag.
  const pinned = useRef<{ base: string; boxes: Map<string, PinnedGrid> }>(
    undefined,
  );
  const [dragging, setDragging] = useState(false);

  const rootGrid = useCallback(
    () => [...grids.current.values()].find(grid => grid.depth === 0),
    [],
  );

  const freeze = useCallback(() => {
    const base = rootGrid();
    if (!base) return;
    const origin = base.element.getBoundingClientRect();
    const relative = (box: DOMRect): PinnedBox => ({
      left: box.left - origin.left,
      top: box.top - origin.top,
      right: box.right - origin.left,
      bottom: box.bottom - origin.top,
    });
    const boxes = new Map<string, PinnedGrid>();
    grids.current.forEach(grid => {
      boxes.set(grid.parentId, {
        hit: relative(grid.bounds.getBoundingClientRect()),
        frame: relative(grid.element.getBoundingClientRect()),
      });
    });
    pinned.current = { base: base.parentId, boxes };
  }, [rootGrid]);

  const arm = useCallback(() => setDragging(true), []);

  // Against the live box rather than a pinned one: the pointer is in viewport
  // coordinates and the canvas scrolls under it. With no root registered
  // there is nothing to be outside of.
  const insideCanvas = useCallback(
    (clientX: number, clientY: number) => {
      const root = rootGrid();
      if (!root) return true;
      const box = root.bounds.getBoundingClientRect();
      const slack = root.rowUnit + root.gap;
      const scroller = scrollerOf(root.element);
      if (!(scroller instanceof Window)) {
        const view = scroller.getBoundingClientRect();
        if (clientX < view.left || clientX > view.right || clientY < view.top) {
          return false;
        }
      }
      return (
        clientX >= box.left - slack &&
        clientX <= box.right + slack &&
        clientY >= box.top - slack
      );
    },
    [rootGrid],
  );

  const release = useCallback(() => {
    pinned.current = undefined;
    setDragging(false);
  }, []);

  /** Every registered grid's child, by the container it belongs to. */
  const parentOf = useCallback(() => {
    const parents = new Map<string, string>();
    grids.current.forEach(grid => {
      grid
        .snapshot()
        .childIds.forEach(child => parents.set(child, grid.parentId));
    });
    return parents;
  }, []);

  const gridAt = useCallback(
    (clientX: number, clientY: number, inside?: string) => {
      const snapshot = pinned.current;
      const base = snapshot && grids.current.get(snapshot.base);
      const origin = base?.element.getBoundingClientRect();
      // Walked from each candidate up to the root, so a grid deeper inside
      // the dragged node is skipped as well as the node's own.
      const parents = inside ? parentOf() : undefined;
      const nested = (parentId: string): boolean => {
        let current: string | undefined = parentId;
        while (current) {
          if (current === inside) return true;
          current = parents?.get(current);
        }
        return false;
      };
      // Also by the DOM: a tab's grid has no grid item of its own, so the
      // walk above stops at the tab and misses the Tabs node holding it.
      const within = (element: HTMLElement): boolean => {
        for (let el = element.parentElement; el; el = el.parentElement) {
          if (el.dataset.nodeId === inside) return true;
        }
        return false;
      };
      let found: GridHit | undefined;
      grids.current.forEach(grid => {
        if (inside && (nested(grid.parentId) || within(grid.element))) return;
        const pinnedGrid =
          snapshot && origin && snapshot.boxes.get(grid.parentId);
        const hit = pinnedGrid
          ? pinnedGrid.hit
          : grid.bounds.getBoundingClientRect();
        const frame = pinnedGrid
          ? pinnedGrid.frame
          : grid.element.getBoundingClientRect();
        // Pinned boxes are relative to the root grid's corner, so the pointer
        // is measured from there too and a scroll moves neither.
        const x = origin ? clientX - origin.left : clientX;
        const y = origin ? clientY - origin.top : clientY;
        // The canvas carries on below its last row.
        //
        // Every other grid is tested against its container's box, which
        // reaches past the rows its children fill (see `bounds`). The root
        // grid has no container, so its box stops at its content. Without
        // this, the page below the canvas belongs to no grid at all, and a
        // widget dragged out of a group and let go there stays in the group,
        // which stretches down to hold it.
        const bottom = grid.depth === 0 ? Infinity : hit.bottom;
        const over =
          x >= hit.left && x <= hit.right && y >= hit.top && y <= bottom;
        // The innermost wins, as it does for presses: a nested grid is always
        // inside its container's, so both match and the deeper one is meant.
        if (over && (!found || grid.depth > found.grid.depth)) {
          found = {
            grid,
            // Back into viewport coordinates, which is what a drop is
            // measured in. The frame, not the box it was found by: a
            // placement is measured from where the grid's first row begins.
            left: (origin?.left ?? 0) + frame.left,
            top: (origin?.top ?? 0) + frame.top,
            width: frame.right - frame.left,
          };
        }
      });
      return found;
    },
    [parentOf],
  );

  const value = useMemo(
    () => ({
      register,
      freeze,
      arm,
      release,
      dragging,
      gridAt,
      insideCanvas,
      landing,
      setLanding,
      extents,
      setExtent,
    }),
    [
      register,
      freeze,
      arm,
      release,
      dragging,
      gridAt,
      insideCanvas,
      landing,
      extents,
      setExtent,
    ],
  );
  return (
    <CanvasDragContext.Provider value={value}>
      {children}
    </CanvasDragContext.Provider>
  );
}

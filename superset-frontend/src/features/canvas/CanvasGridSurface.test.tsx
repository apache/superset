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

import { ReactNode, useContext, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  fireEvent,
  render as baseRender,
  screen,
} from 'spec/helpers/testing-library';
import CanvasGridSurface, {
  crossGridSpans,
  stepsAside,
} from './CanvasGridSurface';
import { CARD_PADDING_UNITS, CanvasWidgetChromeContext } from './widgetChrome';
import { CanvasDragProvider, useCanvasDrag } from './useCanvasDrag';
import {
  CanvasSelectionContext,
  useCanvasSelectionState,
} from './useCanvasSelection';
import { RESIZE_CORNERS } from './gridGeometry';
import type { GridPlacement, SpanConstraints } from './types';

// The layout hook reports gestures through redux.
const render: typeof baseRender = (ui, options) =>
  baseRender(ui, { useRedux: true, ...options });

// jsdom lays nothing out, so the grid is told how wide it is: 1000px over 24
// columns with 16px gaps gives a 42.33px column pitch and a 56px row pitch.
const WIDTH = 1000;
const COL_PITCH = 632 / 24 + 16;
const ROW_PITCH = 56;

const placements: Record<string, GridPlacement> = {
  kpi: { col: 1, row: 1, colSpan: 6, rowSpan: 4 },
  // Well below `kpi`, so the ordinary drags in these tests land on empty
  // space. Dropping squarely onto a widget is a swap, which the tests for
  // that arrange deliberately.
  trend: { col: 1, row: 9, colSpan: 24, rowSpan: 8 },
};

const surface = (
  live: Record<string, GridPlacement>,
  editable: boolean,
  onPlace: jest.Mock,
  constraints: Record<string, SpanConstraints>,
  // Separate from `live`: a node can be a child of the grid without having a
  // resolved placement, and it must stay mounted when it does.
  childIds: string[] = Object.keys(live),
  renderNode: (nodeId: string) => ReactNode = nodeId => (
    <div>{`widget ${nodeId}`}</div>
  ),
  depth = 0,
  onSwap: jest.Mock = jest.fn(),
  onRemove: jest.Mock = jest.fn(),
) => (
  // With a provider, as a canvas always has one: the grids register with it,
  // and it is what knows a drag is running.
  <CanvasDragProvider>
    <CanvasGridSurface
      parentId="root"
      onMove={jest.fn()}
      onSwap={onSwap}
      onRemove={onRemove}
      childIds={childIds}
      columns={24}
      gap={16}
      rowUnit={40}
      placements={live}
      layouts={live}
      constraints={constraints}
      editable={editable}
      depth={depth}
      onPlace={onPlace}
      renderNode={renderNode}
    />
  </CanvasDragProvider>
);

const renderSurface = ({
  editable = true,
  onPlace = jest.fn(),
  constraints = {} as Record<string, SpanConstraints>,
  live = placements,
  childIds = Object.keys(placements),
  renderNode,
  depth = 0,
  onSwap = jest.fn(),
  onRemove = jest.fn(),
}: {
  editable?: boolean;
  onPlace?: jest.Mock;
  onSwap?: jest.Mock;
  onRemove?: jest.Mock;
  constraints?: Record<string, SpanConstraints>;
  live?: Record<string, GridPlacement>;
  childIds?: string[];
  renderNode?: (nodeId: string) => ReactNode;
  depth?: number;
} = {}) => {
  const { rerender, container } = render(
    surface(
      live,
      editable,
      onPlace,
      constraints,
      childIds,
      renderNode,
      depth,
      onSwap,
      onRemove,
    ),
  );
  return Object.assign(onPlace, {
    container,
    onSwap,
    /** Simulate this grid's membership changing, e.g. a node reparented. */
    replaceChildren: (next: string[]) =>
      rerender(
        surface(live, editable, onPlace, constraints, next, renderNode, depth),
      ),
    /** Simulate a write landing while a gesture is still live. */
    replace: (next: Record<string, GridPlacement>) =>
      rerender(
        surface(next, editable, onPlace, constraints, childIds, renderNode),
      ),
    /** Simulate editing being switched off, e.g. a publish starting. */
    setEditable: (next: boolean) =>
      rerender(
        surface(live, next, onPlace, constraints, childIds, renderNode, depth),
      ),
  });
};

/**
 * jsdom's `PointerEvent` carries none of the properties a gesture needs, so
 * the pointer events are built on `MouseEvent`, which does support
 * coordinates and buttons, with the pointer id added on top.
 */
class TestPointerEvent extends MouseEvent {
  pointerId: number;

  constructor(
    type: string,
    init: MouseEventInit & { pointerId?: number } = {},
  ) {
    super(type, { bubbles: true, cancelable: true, ...init });
    this.pointerId = init.pointerId ?? 1;
  }
}

const pointer = (
  handle: HTMLElement,
  type: 'pointerdown' | 'pointermove' | 'pointerup' | 'pointercancel',
  init: MouseEventInit & { pointerId?: number } = {},
) => fireEvent(handle, new TestPointerEvent(type, { pointerId: 1, ...init }));

/** A whole gesture on `handle`, from grab to release. */
const drag = (handle: HTMLElement, dx: number, dy: number) => {
  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: dx, clientY: dy });
  pointer(handle, 'pointerup', { clientX: dx, clientY: dy });
};

const handles = (name: 'Move widget' | 'Resize widget') =>
  screen.getAllByRole('button', {
    name: name === 'Move widget' ? name : /^Resize widget from/,
  });

/**
 * Resize handles for one corner only. Each widget has all four, so a test
 * that means "the bottom-right one" has to say so.
 */
const corners = (container: HTMLElement, corner = 'se') =>
  Array.from(
    container.querySelectorAll(`[data-corner="${corner}"]`),
  ) as HTMLElement[];

/**
 * jsdom never scrolls or lays anything out, so scrolling is simulated by
 * moving the grid's rect, which is what it measures.
 *
 * Any scrolling ancestor moves that rect -- the window, or the app shell's
 * content box, which is what scrolls while the chat panel is open. Reading the
 * window's own offset would miss the second, and Canvas opens that panel by
 * default.
 */
let contentOffsetY = 0;
const scrollTo = (y: number) => {
  contentOffsetY = y;
};

beforeEach(() => {
  contentOffsetY = 0;
});

beforeAll(() => {
  Object.defineProperty(HTMLElement.prototype, 'getBoundingClientRect', {
    configurable: true,
    value(this: HTMLElement) {
      // Only the grid reports a moving origin; everything else stays at zero,
      // which is what jsdom would return anyway.
      const scrolled =
        this.dataset.test === 'canvas-grid-surface' ? -contentOffsetY : 0;
      return {
        x: 0,
        y: scrolled,
        left: 0,
        top: scrolled,
        right: WIDTH,
        bottom: scrolled,
        width: WIDTH,
        height: 0,
        toJSON: () => ({}),
      } as DOMRect;
    },
  });
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
    configurable: true,
    get: () => WIDTH,
  });
  // jsdom has no pointer capture; the gesture only needs it not to throw.
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
});

const rowOf = (container: HTMLElement, nodeId: string) =>
  getComputedStyle(
    container.querySelector(`[data-node-id="${nodeId}"]`) as HTMLElement,
  ).gridRow;

test('hovering the grip says it moves the widget', async () => {
  renderSurface();

  fireEvent.mouseEnter(handles('Move widget')[0]);

  expect(await screen.findByText('Drag to move')).toBeInTheDocument();
});

test('dragging a widget persists the cells it was dropped on', () => {
  const onPlace = renderSurface();

  drag(handles('Move widget')[0], COL_PITCH * 4, ROW_PITCH * 2);

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 5,
      row: 3,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('resizing a widget persists the new spans and leaves its origin alone', () => {
  const onPlace = renderSurface();

  drag(corners(onPlace.container)[0], COL_PITCH * 3, ROW_PITCH);

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 1,
      row: 1,
      colSpan: 9,
      rowSpan: 5,
    },
    expect.anything(),
  );
});

test.each([
  [
    'e',
    COL_PITCH * 3,
    ROW_PITCH * 2,
    { col: 1, row: 1, colSpan: 9, rowSpan: 4 },
  ],
  [
    's',
    COL_PITCH * 3,
    ROW_PITCH * 2,
    { col: 1, row: 1, colSpan: 6, rowSpan: 6 },
  ],
] as const)(
  'dragging the %s edge resizes along that axis only',
  (edge, dx, dy, expected) => {
    const onPlace = renderSurface();
    const zone = onPlace.container.querySelector(
      `[data-node-id="kpi"] [data-edge="${edge}"]`,
    ) as HTMLElement;

    drag(zone, dx, dy);

    expect(onPlace).toHaveBeenCalledWith('kpi', expected, expect.anything());
  },
);

test('every widget can be resized from its four edges, by pointer only', () => {
  const { container } = renderSurface();

  const zones = container.querySelectorAll(
    '[data-node-id="kpi"] [data-test="canvas-resize-edge"]',
  );
  expect(Array.from(zones).map(zone => zone.getAttribute('data-edge'))).toEqual(
    ['n', 'e', 's', 'w'],
  );
  zones.forEach(zone => expect(zone).toHaveAttribute('tabindex', '-1'));
});

test('a drag shows where its edges line up with a neighbour', () => {
  const onPlace = renderSurface();

  pointer(handles('Move widget')[0], 'pointerdown', {
    button: 0,
    clientX: 0,
    clientY: 0,
  });
  // Down two rows, still in column 1: its left edge meets the trend's.
  pointer(handles('Move widget')[0], 'pointermove', {
    clientX: 0,
    clientY: ROW_PITCH * 2,
  });

  expect(
    onPlace.container.querySelectorAll('[data-test="canvas-snap-guide"]')
      .length,
  ).toBeGreaterThan(0);
  pointer(handles('Move widget')[0], 'pointerup', {
    clientX: 0,
    clientY: ROW_PITCH * 2,
  });
  expect(
    onPlace.container.querySelector('[data-test="canvas-snap-guide"]'),
  ).toBeNull();
});

test('a resize stops at the span limits the widget declares', () => {
  const onPlace = renderSurface({ constraints: { kpi: { maxColSpan: 8 } } });

  drag(corners(onPlace.container)[0], COL_PITCH * 10, 0);

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 1,
      row: 1,
      colSpan: 8,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('a gesture too small to reach the next cell changes nothing', () => {
  const onPlace = renderSurface();

  drag(handles('Move widget')[0], 8, 10);

  expect(onPlace).not.toHaveBeenCalled();
});

test('a cancelled gesture is not persisted', () => {
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });
  pointer(handle, 'pointercancel');

  expect(onPlace).not.toHaveBeenCalled();
});

test('Escape abandons a drag, and the release after it writes nothing', () => {
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');
  const before = rowOf(onPlace.container, 'trend');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: 0, clientY: ROW_PITCH * 4 });
  expect(screen.getByTestId('canvas-drop-preview')).toBeInTheDocument();

  fireEvent.keyDown(window, { key: 'Escape' });

  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();
  expect(rowOf(onPlace.container, 'trend')).toBe(before);

  pointer(handle, 'pointerup', { clientX: 0, clientY: ROW_PITCH * 4 });

  expect(onPlace).not.toHaveBeenCalled();
});

test('a widget let go of off the canvas is not dropped', () => {
  // Above the grid is the page header and the navbar; nothing there to drop
  // on. Snapping to row 1 instead pushed everything down.
  const onPlace = renderSurface();
  const [, handle] = handles('Move widget');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: 0, clientY: -ROW_PITCH * 2 });
  // No drop is previewed off the canvas, and the neighbours stay put.
  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();
  expect(document.documentElement.style.cursor).toBe('not-allowed');

  pointer(handle, 'pointerup', { clientX: 0, clientY: -ROW_PITCH * 2 });

  expect(onPlace).not.toHaveBeenCalled();
});

test('the navbar is off the canvas however far the page has scrolled', () => {
  // Scrolled, the grid's own box reaches up behind the navbar.
  const onPlace = renderSurface();
  const scroller = onPlace.container;
  scroller.style.overflowY = 'auto';
  Object.defineProperty(scroller, 'scrollHeight', { value: 2000 });
  Object.defineProperty(scroller, 'clientHeight', { value: 700 });
  // Defined, not assigned: the prototype's mock is not writable.
  Object.defineProperty(scroller, 'getBoundingClientRect', {
    value: () => ({ left: 0, right: WIDTH, top: 60, bottom: 760 }) as DOMRect,
  });
  scrollTo(ROW_PITCH * 8);
  const [, handle] = handles('Move widget');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 300 });
  pointer(handle, 'pointermove', { clientX: 0, clientY: 30 });
  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();
  pointer(handle, 'pointerup', { clientX: 0, clientY: 30 });

  expect(onPlace).not.toHaveBeenCalled();
});

test('beside the canvas counts as off it too', () => {
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', {
    clientX: WIDTH + ROW_PITCH * 2,
    clientY: 0,
  });
  pointer(handle, 'pointerup', { clientX: WIDTH + ROW_PITCH * 2, clientY: 0 });

  expect(onPlace).not.toHaveBeenCalled();
});

test('below the canvas is still on it, since the grid grows that way', () => {
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  drag(handle, 0, ROW_PITCH * 40);

  expect(onPlace).toHaveBeenCalled();
});

test('a drag carried just past the top edge still drops on the first row', () => {
  // A hand overshooting the top by less than a row is aiming at row 1, not
  // leaving. Only well clear of the canvas does a release abandon the drag.
  const onPlace = renderSurface();

  drag(handles('Move widget')[0], COL_PITCH * 4, -ROW_PITCH / 2);

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    { col: 5, row: 1, colSpan: 6, rowSpan: 4 },
    expect.anything(),
  );
});

test('a drag shows where the widget would land', () => {
  renderSurface();
  const [handle] = handles('Move widget');

  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(screen.getByTestId('canvas-drop-preview')).toBeInTheDocument();

  pointer(handle, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();
});

test('arrow keys move a widget a cell at a time', () => {
  const onPlace = renderSurface();

  fireEvent.keyDown(handles('Move widget')[0], { key: 'ArrowRight' });

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 2,
      row: 1,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('arrow keys on the resize corner resize a cell at a time', () => {
  const onPlace = renderSurface();

  fireEvent.keyDown(corners(onPlace.container)[0], { key: 'ArrowDown' });

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 1,
      row: 1,
      colSpan: 6,
      rowSpan: 5,
    },
    expect.anything(),
  );
});

test('a non-primary button does not start a gesture', () => {
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  pointer(handle, 'pointerdown', { button: 2, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });
  pointer(handle, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(onPlace).not.toHaveBeenCalled();
});

test('a view-only surface renders the widgets with no handles', () => {
  renderSurface({ editable: false });

  expect(screen.getByText('widget kpi')).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Move widget' }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: /^Resize widget from/ }),
  ).not.toBeInTheDocument();
});

test('the drop lands where the pointer was released, not where it last moved', () => {
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: COL_PITCH, clientY: 0 });
  // The pointer travels further before the release reports its own position.
  pointer(handle, 'pointerup', { clientX: COL_PITCH * 5, clientY: 0 });

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 6,
      row: 1,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('a cancel from a different pointer leaves the gesture alone', () => {
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  pointer(handle, 'pointerdown', {
    button: 0,
    pointerId: 1,
    clientX: 0,
    clientY: 0,
  });
  pointer(handle, 'pointermove', {
    pointerId: 1,
    clientX: COL_PITCH * 4,
    clientY: 0,
  });
  // A second pointer going away must not discard the first one's drag.
  pointer(handle, 'pointercancel', { pointerId: 2 });
  pointer(handle, 'pointerup', {
    pointerId: 1,
    clientX: COL_PITCH * 4,
    clientY: 0,
  });

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 5,
      row: 1,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('a write landing mid-gesture does not move the ground under the pointer', () => {
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  // Grab 'kpi' at row 1 and drag two rows down: it is heading for row 3.
  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: 0, clientY: ROW_PITCH * 2 });

  // Mid-gesture, the server resolves a sibling's drop and pushes 'kpi' to
  // row 9 — the kind of thing a draft poll or another drag's response does.
  onPlace.replace({
    ...placements,
    kpi: { col: 1, row: 9, colSpan: 6, rowSpan: 4 },
  });

  pointer(handle, 'pointerup', { clientX: 0, clientY: ROW_PITCH * 2 });

  // The drop is two rows from where the user grabbed it, not from row 9.
  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 1,
      row: 3,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('a click on a handle does not revert a write that landed mid-hold', () => {
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  // Pressed and released with no movement, so the gesture resolves back to
  // where 'kpi' was grabbed.
  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });

  // While the button is held, a draft poll or another editor's resize moves
  // 'kpi'. Committing the unmoved gesture now would write row 1 back over it.
  onPlace.replace({
    ...placements,
    kpi: { col: 1, row: 9, colSpan: 6, rowSpan: 4 },
  });

  pointer(handle, 'pointerup', { clientX: 0, clientY: 0 });

  expect(onPlace).not.toHaveBeenCalled();
});

test('a widget with no resolved placement renders, with no handles', () => {
  // Still a child of the grid, so it stays mounted; it just has nowhere to be
  // dragged from, so it gets no handles while its sibling keeps its own.
  renderSurface({
    live: { trend: placements.trend },
    childIds: ['kpi', 'trend'],
  });

  expect(screen.getByText('widget kpi')).toBeInTheDocument();
  expect(handles('Move widget')).toHaveLength(1);
  expect(handles('Resize widget')).toHaveLength(RESIZE_CORNERS.length);
});

test('a second pointer cannot steal a live gesture', () => {
  const onPlace = renderSurface();
  const [first, second] = handles('Move widget');

  // One finger grabs 'kpi'.
  pointer(first, 'pointerdown', {
    button: 0,
    pointerId: 1,
    clientX: 0,
    clientY: 0,
  });
  // Another touches 'trend's handle: also button 0, so only an explicit guard
  // stops it replacing the live gesture and stranding the first pointer.
  pointer(second, 'pointerdown', {
    button: 0,
    pointerId: 2,
    clientX: 0,
    clientY: 0,
  });

  // The first finger finishes its drag and is still the one that commits.
  pointer(first, 'pointermove', {
    pointerId: 1,
    clientX: COL_PITCH * 4,
    clientY: 0,
  });
  pointer(first, 'pointerup', {
    pointerId: 1,
    clientX: COL_PITCH * 4,
    clientY: 0,
  });

  expect(onPlace).toHaveBeenCalledTimes(1);
  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 5,
      row: 1,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

/** A widget holding its own state, as filter.select and tabs do. */
const Stateful = ({ nodeId }: { nodeId: string }) => {
  const [picked, setPicked] = useState('');
  return (
    <div>
      <button type="button" onClick={() => setPicked('EMEA')}>
        {`pick ${nodeId}`}
      </button>
      <span>{`${nodeId} picked=${picked}`}</span>
    </div>
  );
};

test('a widget keeps its own state when editing is switched off and back on', () => {
  // Swapping the element type around a widget remounts it, losing state the
  // widget owns: a filter would forget its selection while the charts stayed
  // filtered. Publish flips `editable`, and flips it back when it fails.
  const onPlace = renderSurface({
    renderNode: nodeId => <Stateful nodeId={nodeId} />,
  });

  fireEvent.click(screen.getByRole('button', { name: 'pick kpi' }));
  expect(screen.getByText('kpi picked=EMEA')).toBeInTheDocument();

  onPlace.setEditable(false);
  expect(screen.getByText('kpi picked=EMEA')).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Move widget' }),
  ).not.toBeInTheDocument();

  onPlace.setEditable(true);
  expect(screen.getByText('kpi picked=EMEA')).toBeInTheDocument();
  expect(handles('Move widget')).toHaveLength(2);
});

test('a gesture is released when editing stops mid-drag', () => {
  // Its handle unmounts, so no up or cancel event can ever reach it. Left
  // live, the one-gesture-at-a-time guard would block every later drag.
  const onPlace = renderSurface();
  pointer(handles('Move widget')[0], 'pointerdown', {
    button: 0,
    clientX: 0,
    clientY: 0,
  });
  pointer(handles('Move widget')[0], 'pointermove', {
    clientX: COL_PITCH * 4,
    clientY: 0,
  });
  expect(screen.getByTestId('canvas-drop-preview')).toBeInTheDocument();

  onPlace.setEditable(false);

  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();

  // Editing resumes and dragging still works, rather than being dead.
  onPlace.setEditable(true);
  drag(handles('Move widget')[0], COL_PITCH * 4, 0);

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 5,
      row: 1,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('a gesture is released when its node stops being placeable', () => {
  const onPlace = renderSurface();
  pointer(handles('Move widget')[0], 'pointerdown', {
    button: 0,
    clientX: 0,
    clientY: 0,
  });
  pointer(handles('Move widget')[0], 'pointermove', {
    clientX: COL_PITCH * 4,
    clientY: 0,
  });

  // A draft poll removes 'kpi' from the resolved placements.
  onPlace.replace({ trend: placements.trend });

  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();
  // The surviving widget is still draggable.
  drag(handles('Move widget')[0], 0, ROW_PITCH);
  expect(onPlace).toHaveBeenCalledWith(
    'trend',
    {
      col: 1,
      row: 10,
      colSpan: 24,
      rowSpan: 8,
    },
    expect.anything(),
  );
});

test('a gesture is released when its node moves to another grid', () => {
  // The node is still placed somewhere on the canvas, so a placements-only
  // check misses it -- but its handle has unmounted from this grid, so no
  // up, cancel or lost-capture event can ever reach it. Left live, the
  // one-gesture guard would block every later drag on this grid.
  const onPlace = renderSurface();
  pointer(handles('Move widget')[0], 'pointerdown', {
    button: 0,
    clientX: 0,
    clientY: 0,
  });
  pointer(handles('Move widget')[0], 'pointermove', {
    clientX: COL_PITCH * 4,
    clientY: 0,
  });
  expect(screen.getByTestId('canvas-drop-preview')).toBeInTheDocument();

  // A draft poll moves 'kpi' into another container: still placed, no longer
  // a child of this grid.
  onPlace.replaceChildren(['trend']);

  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();
  // And this grid still works.
  drag(handles('Move widget')[0], 0, ROW_PITCH);
  expect(onPlace).toHaveBeenCalledWith(
    'trend',
    {
      col: 1,
      row: 10,
      colSpan: 24,
      rowSpan: 8,
    },
    expect.anything(),
  );
});

test('an abandoned gesture lets the shared drag state go too', () => {
  // The canvas-wide half of the gesture: without it every widget keeps its
  // drag outline after the gesture it belonged to is gone.
  const DragProbe = () => (
    <span data-test="drag-probe">{String(useCanvasDrag().dragging)}</span>
  );
  const grid = (live: Record<string, GridPlacement>) => (
    <CanvasDragProvider>
      <CanvasGridSurface
        parentId="root"
        onMove={jest.fn()}
        onSwap={jest.fn()}
        onRemove={jest.fn()}
        childIds={Object.keys(live)}
        columns={24}
        gap={16}
        rowUnit={40}
        placements={live}
        layouts={live}
        constraints={{}}
        editable
        depth={0}
        onPlace={jest.fn()}
        renderNode={nodeId => <div>{`widget ${nodeId}`}</div>}
      />
      <DragProbe />
    </CanvasDragProvider>
  );
  const { rerender } = render(grid(placements));
  pointer(handles('Move widget')[0], 'pointerdown', {
    button: 0,
    clientX: 0,
    clientY: 0,
  });
  pointer(handles('Move widget')[0], 'pointermove', {
    clientX: COL_PITCH * 4,
    clientY: 0,
  });
  expect(screen.getByTestId('drag-probe')).toHaveTextContent('true');

  rerender(grid({ trend: placements.trend }));

  expect(screen.getByTestId('drag-probe')).toHaveTextContent('false');
});

const gripStyle = () => getComputedStyle(handles('Move widget')[0]);
const removeStyle = () =>
  getComputedStyle(screen.getAllByRole('button', { name: 'Remove widget' })[0]);

test("a root grid's handles cluster in the widget's top right", () => {
  // Centred on the title row (8 units) and 6 units square: the remove button
  // 4 units in from the right edge, the grip a unit left of it. Nothing of
  // the widget's is up there while editing, and the title on the left is
  // never under either.
  renderSurface();

  expect(removeStyle().top).toBe('4px');
  expect(removeStyle().right).toBe('16px');
  expect(removeStyle().width).toBe('24px');
  expect(removeStyle().height).toBe('24px');
  expect(gripStyle().top).toBe('4px');
  expect(gripStyle().right).toBe('44px');
  expect(gripStyle().width).toBe('24px');
  expect(gripStyle().height).toBe('24px');
});

/** Nested, and sitting right where the container's own handles are. */
const underContainerHandles = {
  live: { wide: { col: 1, row: 1, colSpan: 24, rowSpan: 4 } },
  childIds: ['wide'],
  depth: 1,
};

test("a nested grid moves its handles clear of its container's", () => {
  // A container's box ends where its first row's last child does and its
  // handles paint last, so sharing the top-right spot would let them swallow
  // clicks meant for the child's. The child's cluster moves one cluster's
  // width left of it rather than down, so the handles stay level with the
  // title.
  renderSurface(underContainerHandles);

  expect(gripStyle().top).toBe('4px');
  expect(removeStyle().right).toBe('72px');
  expect(gripStyle().right).toBe('100px');
});

test('a nested widget clear of that corner keeps its handles in its own', () => {
  // Short of the container's last column, so nothing of the container's is
  // up there to clear.
  renderSurface({
    live: { beside: { col: 7, row: 1, colSpan: 6, rowSpan: 4 } },
    childIds: ['beside'],
    depth: 1,
  });

  expect(gripStyle().right).toBe('44px');
});

test('a nested widget below the first row keeps its handles in its corner', () => {
  // The container's handles are at the top of its box; a child further down
  // is nowhere near them, however wide it is.
  renderSurface({
    live: { lower: { col: 1, row: 3, colSpan: 24, rowSpan: 4 } },
    childIds: ['lower'],
    depth: 1,
  });

  expect(gripStyle().right).toBe('44px');
});

test('a nested handle stays inside a short widget', () => {
  // A one-row widget renders 40px tall. Stepping the handles down would put
  // them over the widget below, where they would take presses meant for that
  // one; stepping them left keeps them on the widget's top edge.
  renderSurface({
    live: { short: { col: 1, row: 1, colSpan: 24, rowSpan: 1 } },
    childIds: ['short'],
    depth: 1,
  });

  expect(gripStyle().top).toBe('4px');
  expect(gripStyle().right).toBe('100px');
});

test('a hidden handle does not take presses', () => {
  // Handles are only transparent at rest. Without this they would still win
  // the hit test over whatever they sit above.
  renderSurface();

  expect(getComputedStyle(handles('Move widget')[0]).pointerEvents).toBe(
    'none',
  );
});

const cornerBottom = (container: HTMLElement, corner = 'se') =>
  getComputedStyle(corners(container, corner)[0]).bottom;

test("the root grid's resize corner sits on the widget's own corner", () => {
  const onPlace = renderSurface();

  // On the widget's frame, which sits 2 units outside its box.
  expect(cornerBottom(onPlace.container)).toBe('-8px');
});

test("a nested grid's resize corner sits on its frame too", () => {
  // Not stepped in for its container's: only the innermost hovered widget's
  // handles take presses, so the two corners never compete.
  const onPlace = renderSurface({ depth: 1 });

  expect(cornerBottom(onPlace.container)).toBe('-8px');
  expect(cornerBottom(onPlace.container, 'sw')).toBe('-8px');
});

test('a drag follows the content when it scrolls under the pointer', () => {
  // Pointer coordinates are relative to the viewport, so scrolling while
  // holding moves the content under a still pointer. Without compensating,
  // the drag reports no movement and the drop writes nothing. Measured from
  // the grid's own rect rather than the window's scroll offset, because with
  // the chat panel open -- which Canvas does by default -- the shell is locked
  // and it is the content box that scrolls.
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  scrollTo(ROW_PITCH * 2);
  // Released at the same screen position, two rows further down the content.
  pointer(handle, 'pointerup', { clientX: 0, clientY: 0 });

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 1,
      row: 3,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('each widget wrapper is marked so the innermost one can be detected', () => {
  // The hover rule narrows to the innermost widget with
  // `:not(:has(.canvas-interactive:hover))`, which silently stops working if
  // this class goes away. jsdom cannot evaluate `:has()` against a hover
  // state, so the class itself is what is pinned here.
  const { container } = renderSurface();

  expect(container.querySelectorAll('.canvas-interactive')).toHaveLength(2);
});

test('a drop onto one widget exchanges places with it, before the drop', () => {
  // Live reflow: the same rules the write will apply run on every move, so
  // nothing jumps once it lands. Landing squarely on one widget is a swap --
  // it takes the slot the dragged one came from.
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  expect(rowOf(onPlace.container, 'trend')).toContain('9');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  // 'kpi' is 4 rows tall at row 1; eight rows down puts it on 'trend'.
  pointer(handle, 'pointermove', { clientX: 0, clientY: ROW_PITCH * 8 });

  // 'trend' takes row 1, which 'kpi' has just left.
  expect(rowOf(onPlace.container, 'trend')).toContain('1/');

  pointer(handle, 'pointerup', { clientX: 0, clientY: ROW_PITCH * 8 });

  // And both are written together, as the exchange they are: a `place` would
  // move one and leave the other to be pushed somewhere by the server.
  expect(onPlace).not.toHaveBeenCalled();
  expect(onPlace.onSwap).toHaveBeenCalledTimes(1);
  expect(onPlace.onSwap).toHaveBeenCalledWith(
    'kpi',
    { col: 1, row: 9, colSpan: 6, rowSpan: 4 },
    'trend',
    // 'trend' keeps its own size in the slot 'kpi' left.
    { col: 1, row: 1, colSpan: 24, rowSpan: 8 },
    'drag',
  );
});

test('a pointer resting on a boundary does not flicker the whole grid', () => {
  // Two cells either side of a boundary swap places as nearest exactly
  // halfway between them, so a hand held there would flip the preview -- and
  // with it every neighbour that moves aside -- back and forth on a pixel of
  // tremor. The reading in hand keeps it across a quarter of a cell, which is
  // what makes holding still look like holding still.
  renderSurface();
  const [handle] = handles('Move widget');
  const previewCol = () =>
    getComputedStyle(screen.getByTestId('canvas-drop-preview')).gridColumn;

  // The boundary between columns 3 and 4 sits two and a half columns over.
  const boundary = COL_PITCH * 2.5;
  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: boundary - 2, clientY: 0 });

  const settled = previewCol();
  const walk: string[] = [];
  [2, -2, 2, -2, 2].forEach(nudgeBy => {
    pointer(handle, 'pointermove', { clientX: boundary + nudgeBy, clientY: 0 });
    walk.push(previewCol());
  });

  expect(walk).toEqual(walk.map(() => settled));

  // Not frozen, though: a pointer that has plainly moved on takes the cell it
  // moved to.
  pointer(handle, 'pointermove', { clientX: COL_PITCH * 2.9, clientY: 0 });

  expect(previewCol()).not.toBe(settled);
});

test('a release inside the sticky band lands on the cell that was shown', () => {
  // The release re-reads the pointer, so it has to be told which reading was
  // in hand as well. Without that it takes the cell the pointer is nearest
  // while the outline is still marking the one stickiness held -- the preview
  // disagreeing with the write, which is the whole thing this is built to
  // rule out.
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');
  const boundary = COL_PITCH * 2.5;

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: boundary - 2, clientY: 0 });
  // Just over the boundary, where the far cell is nearer but not by enough.
  pointer(handle, 'pointermove', { clientX: boundary + 2, clientY: 0 });

  expect(
    getComputedStyle(screen.getByTestId('canvas-drop-preview')).gridColumn,
  ).toBe('3/span 6');

  pointer(handle, 'pointerup', { clientX: boundary + 2, clientY: 0 });

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 3,
      row: 1,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('a drop that only partly covers a widget still trades with it', () => {
  // Asking the pointer to find the other widget's own corner before a trade
  // is on the table is asking for an accuracy the gesture does not have. It
  // also wrecks a packed row: read as a plain drop, the tile lands where it
  // was put and shoves the one it overlapped aside, which shoves the next,
  // until the last runs out of room and wraps onto a row of its own.
  const onSwap = jest.fn();
  const onPlace = renderSurface({ onSwap });
  const [handle] = handles('Move widget');

  // 'kpi' is 4 rows tall at row 1; seven rows down reaches into 'trend' at
  // row 9 without landing squarely on it.
  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: 0, clientY: ROW_PITCH * 7 });

  // 'trend' takes the slot 'kpi' came from, rather than being pushed down.
  expect(rowOf(onPlace.container, 'trend')).toContain('1/');

  pointer(handle, 'pointerup', { clientX: 0, clientY: ROW_PITCH * 7 });

  expect(onPlace).not.toHaveBeenCalled();
  expect(onSwap).toHaveBeenCalledWith(
    'kpi',
    { col: 1, row: 9, colSpan: 6, rowSpan: 4 },
    'trend',
    { col: 1, row: 1, colSpan: 24, rowSpan: 8 },
    expect.anything(),
  );
});

test('a drop straddling two widgets pushes them down instead', () => {
  // Only a definite landing is an exchange. Across two widgets there is no
  // single partner to trade with, so reading order decides and the ones it
  // lands among move down.
  const onPlace = jest.fn();
  const stacked = {
    a: { col: 1, row: 1, colSpan: 24, rowSpan: 2 },
    b: { col: 1, row: 3, colSpan: 24, rowSpan: 2 },
    c: { col: 1, row: 5, colSpan: 24, rowSpan: 2 },
  };
  render(
    <CanvasDragProvider>
      <CanvasGridSurface
        parentId="root"
        onMove={jest.fn()}
        onSwap={jest.fn()}
        onRemove={jest.fn()}
        childIds={['a', 'b', 'c']}
        columns={24}
        gap={16}
        rowUnit={40}
        placements={stacked}
        layouts={stacked}
        constraints={{}}
        editable
        depth={0}
        onPlace={onPlace}
        renderNode={nodeId => <div>{`widget ${nodeId}`}</div>}
      />
    </CanvasDragProvider>,
  );

  // 'a' is two rows tall; two rows down straddles 'b' and 'c'.
  const [handle] = handles('Move widget');
  drag(handle, 0, ROW_PITCH * 3);

  expect(onPlace).toHaveBeenCalledWith(
    'a',
    {
      col: 1,
      row: 4,
      colSpan: 24,
      rowSpan: 2,
    },
    expect.anything(),
  );
});

test('neighbours go back when a gesture is abandoned', () => {
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');
  const before = rowOf(onPlace.container, 'trend');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: 0, clientY: ROW_PITCH * 4 });
  pointer(handle, 'pointercancel');

  expect(rowOf(onPlace.container, 'trend')).toBe(before);
});

test('the drop outline no longer carries an error state', () => {
  // Overlap is shown by the neighbours moving, not by colouring this red.
  renderSurface();
  const [handle] = handles('Move widget');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: 0, clientY: ROW_PITCH * 4 });

  const outline = screen.getByTestId('canvas-drop-preview');
  expect(outline).not.toHaveAttribute('data-colliding');
  expect(outline).not.toHaveAttribute('title');
});

const widgetBody = (container: HTMLElement, nodeId: string) =>
  container.querySelector(
    `[data-node-id="${nodeId}"] .canvas-interactive`,
  ) as HTMLElement;

test('the widget body itself can be dragged in a plan', () => {
  // The grip is small and hover-only, so the whole widget is a drag source
  // where editing is allowed.
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(body, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });
  pointer(body, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 5,
      row: 1,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

/** Widgets lift while being dragged, which is how "is it dragging" is read. */
const liftedOpacity = (container: HTMLElement, nodeId: string) =>
  getComputedStyle(
    container.querySelector(`[data-node-id="${nodeId}"]`) as HTMLElement,
  ).opacity;

test("an unmoved press reaches the widget's own controls", () => {
  // The real point of the threshold: a press that is not a drag must not be
  // captured by the wrapper, or the release and the click after it are
  // retargeted and the widget's own button never fires. Pointer capture is
  // stubbed here, so this asserts the click itself rather than the lift.
  const clicked = jest.fn();
  const onPlace = renderSurface({
    renderNode: nodeId => (
      <button type="button" onClick={clicked}>{`open ${nodeId}`}</button>
    ),
  });
  const button = screen.getByRole('button', { name: 'open kpi' });

  pointer(button, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(button, 'pointerup', { clientX: 0, clientY: 0 });
  fireEvent.click(button);

  expect(clicked).toHaveBeenCalledTimes(1);
  expect(onPlace).not.toHaveBeenCalled();
});

test('an unmoved press never takes the pointer', () => {
  // Capturing on pointerdown is what retargets the release, so the capture
  // itself is asserted rather than only its visible consequence.
  const capture = jest.spyOn(HTMLElement.prototype, 'setPointerCapture');
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');
  capture.mockClear();

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(body, 'pointermove', { clientX: 2, clientY: 1 });

  expect(capture).not.toHaveBeenCalled();

  // Once it is really a drag, the pointer is taken.
  pointer(body, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });
  expect(capture).toHaveBeenCalled();
  capture.mockRestore();
});

test('a press on a widget body that barely moves stays a click', () => {
  // Otherwise every click on a chart in a plan would make the widget lift and
  // follow the pointer for a frame before settling back.
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(body, 'pointermove', { clientX: 2, clientY: 1 });

  // Not dragging: no lift (the property is only set while dragging), and
  // nothing previewed.
  expect(liftedOpacity(onPlace.container, 'kpi')).not.toBe('0.85');
  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();

  pointer(body, 'pointerup', { clientX: 2, clientY: 1 });

  expect(onPlace).not.toHaveBeenCalled();
});

test('a body press past the threshold does start dragging', () => {
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(body, 'pointermove', { clientX: 10, clientY: 0 });

  expect(liftedOpacity(onPlace.container, 'kpi')).toBe('0.85');
});

test('a body drag arms once the pointer has really travelled', () => {
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  // Past the threshold but less than a cell: armed, though it snaps back to
  // where it started, so nothing is written on release.
  pointer(body, 'pointermove', { clientX: 10, clientY: 0 });

  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();

  pointer(body, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(screen.getByTestId('canvas-drop-preview')).toBeInTheDocument();
});

test('the body is not a drag source on a published canvas', () => {
  const onPlace = renderSurface({ editable: false });
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(body, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });
  pointer(body, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(onPlace).not.toHaveBeenCalled();
});

/**
 * Drags a *different* widget and asserts it moved, as proof the grid is free.
 *
 * It has to be a different one: a stranded gesture reuses the same pointer id,
 * so a recovery drag on the same widget from the same point would be
 * indistinguishable from the stranded gesture finally committing.
 */
const recover = (onPlace: jest.Mock & { container: HTMLElement }) => {
  drag(handles('Move widget')[1], 0, ROW_PITCH * 2);

  expect(onPlace).toHaveBeenCalledWith(
    'trend',
    {
      col: 1,
      row: 11,
      colSpan: 24,
      rowSpan: 8,
    },
    expect.anything(),
  );
};

test('a press released away from the widget still frees the grid', () => {
  // An unarmed press holds no pointer capture -- it has to let a click
  // through -- so its release lands wherever the pointer is, which need not
  // be this widget or even this grid. A release the grid never sees would
  // leave the gesture live, and since only one may be live at a time, every
  // later drag and resize here would be refused.
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(document.body, 'pointerup', { clientX: 0, clientY: 0 });

  // Nothing was dragged, and the grid still takes a new gesture.
  expect(onPlace).not.toHaveBeenCalled();
  recover(onPlace);
});

/** A widget that handles `pointerup` itself and stops it going any further. */
const Swallow = ({ label }: { label: string }) => (
  <div
    ref={node => {
      node?.addEventListener('pointerup', event => event.stopPropagation());
    }}
  >
    {label}
  </div>
);

test('a widget that swallows the release does not strand the gesture', () => {
  const onPlace = renderSurface({
    renderNode: nodeId => <Swallow label={`widget ${nodeId}`} />,
  });
  const body = widgetBody(onPlace.container, 'kpi');
  const swallow = screen.getByText('widget kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(swallow, 'pointerup', { clientX: 0, clientY: 0 });

  expect(onPlace).not.toHaveBeenCalled();
  recover(onPlace);
});

test('a drag that leaves the widget before the threshold still arms', () => {
  // A flick can put the first move event well outside the widget, so arming
  // cannot depend on the widget seeing the move either.
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(document.body, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });
  pointer(document.body, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 5,
      row: 1,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

const controls: [string, (nodeId: string) => ReactNode][] = [
  ['a form control', nodeId => <input aria-label={`control ${nodeId}`} />],
  [
    'a range slider',
    nodeId => (
      <input type="range" aria-label={`control ${nodeId}`} defaultValue={5} />
    ),
  ],
  [
    'a slider handle',
    // Antd's Slider handle is a div carrying the role, not an input, which is
    // why the role is matched as well as the tag.
    nodeId => (
      // eslint-disable-next-line jsx-a11y/prefer-tag-over-role
      <div role="slider" aria-valuenow={5} aria-label={`control ${nodeId}`} />
    ),
  ],
  [
    'an opted-out element',
    nodeId => <div data-canvas-no-drag aria-label={`control ${nodeId}`} />,
  ],
];

test.each(controls)(
  'a press on %s inside a widget does not move it',
  (_name, control) => {
    // These handle press-and-drag themselves. Turning that into a widget move
    // would make a range filter impossible to set while a plan is open.
    const onPlace = renderSurface({ renderNode: control });
    const target = screen.getByLabelText('control kpi');

    pointer(target, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
    pointer(target, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });
    pointer(target, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });

    expect(onPlace).not.toHaveBeenCalled();
  },
);

/** A widget whose content overflows, so its scroll container has a scrollbar. */
const scrolling = (container: HTMLElement, nodeId: string) => {
  const content = container.querySelector(
    `[data-node-id="${nodeId}"] .canvas-interactive > div`,
  ) as HTMLElement;
  // jsdom lays nothing out, so the overflow is declared rather than produced.
  Object.defineProperty(content, 'scrollHeight', {
    configurable: true,
    value: 4000,
  });
  Object.defineProperty(content, 'clientHeight', {
    configurable: true,
    value: 200,
  });
  return content;
};

test("a press on a tall widget's scrollbar scrolls it rather than moving it", () => {
  // A table is the common case: it scrolls inside its cells, and dragging the
  // scrollbar has to keep scrolling it once a plan is open.
  const onPlace = renderSurface({
    renderNode: nodeId => (
      <div style={{ height: 4000 }}>{`tall ${nodeId}`}</div>
    ),
  });
  const content = scrolling(onPlace.container, 'kpi');

  // Past the right edge of the content box, which is where the scrollbar is.
  const onBar = { clientX: WIDTH + 4, clientY: 50 };
  pointer(content, 'pointerdown', { button: 0, ...onBar });
  pointer(content, 'pointermove', { ...onBar, clientY: ROW_PITCH * 2 });
  pointer(content, 'pointerup', { ...onBar, clientY: ROW_PITCH * 2 });

  expect(onPlace).not.toHaveBeenCalled();
});

test('a press inside a tall widget still drags it', () => {
  // The other side of the check above: only the scrollbar is excluded, not
  // the whole of a widget that happens to scroll.
  const onPlace = renderSurface({
    renderNode: nodeId => (
      <div style={{ height: 4000 }}>{`tall ${nodeId}`}</div>
    ),
  });
  const content = scrolling(onPlace.container, 'kpi');

  pointer(content, 'pointerdown', { button: 0, clientX: 10, clientY: 50 });
  pointer(content, 'pointermove', { clientX: 10 + COL_PITCH * 4, clientY: 50 });
  pointer(content, 'pointerup', { clientX: 10 + COL_PITCH * 4, clientY: 50 });

  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 5,
      row: 1,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('text in a widget is not selectable while a plan is open', () => {
  // Dragging across a table would otherwise select its text and move the
  // widget at once. In a plan the drag wins; a published canvas selects
  // normally.
  const editing = renderSurface();
  const published = renderSurface({ editable: false });
  const content = (container: HTMLElement) =>
    container.querySelector(
      '[data-node-id="kpi"] .canvas-interactive > div',
    ) as HTMLElement;

  expect(getComputedStyle(content(editing.container)).userSelect).toBe('none');
  expect(getComputedStyle(content(published.container)).userSelect).not.toBe(
    'none',
  );
});

test('every widget offers all four resize corners, each named', () => {
  const onPlace = renderSurface();

  RESIZE_CORNERS.forEach(corner => {
    expect(corners(onPlace.container, corner)).toHaveLength(2);
  });
  // Named individually, so a screen reader can tell them apart.
  expect(
    screen.getAllByRole('button', { name: /Resize widget from the top left/ }),
  ).toHaveLength(2);
});

test('a north-west drag at the grid origin has nowhere to grow', () => {
  // 'kpi' already starts at col 1 row 1, so pulling up and left cannot widen
  // it; the placement is unchanged and nothing is written.
  const onPlace = renderSurface();

  drag(corners(onPlace.container, 'nw')[0], -COL_PITCH * 2, -ROW_PITCH);

  expect(onPlace).not.toHaveBeenCalled();
});

test('a north-west drag on a widget away from the edge grows up and left', () => {
  const onPlace = renderSurface({
    live: { mid: { col: 10, row: 5, colSpan: 6, rowSpan: 4 } },
    childIds: ['mid'],
  });

  drag(corners(onPlace.container, 'nw')[0], -COL_PITCH * 2, -ROW_PITCH * 1);

  // Bottom-right stays at col 15, row 8.
  expect(onPlace).toHaveBeenCalledWith(
    'mid',
    {
      col: 8,
      row: 4,
      colSpan: 8,
      rowSpan: 5,
    },
    expect.anything(),
  );
});

test('all four corners sit at the widget corners, none singled out', () => {
  // The north-east one used to be pushed down to clear a widget's controls,
  // which looked like a mistake. WithQuery steps those aside while a plan is
  // open instead, so the four handles are symmetric.
  const onPlace = renderSurface();
  const edge = (corner: string, side: 'top' | 'bottom') =>
    getComputedStyle(corners(onPlace.container, corner)[0])[side];

  // On the widget's frame, which sits 2 units outside its box.
  expect(edge('nw', 'top')).toBe('-8px');
  expect(edge('ne', 'top')).toBe('-8px');
  expect(edge('sw', 'bottom')).toBe('-8px');
  expect(edge('se', 'bottom')).toBe('-8px');
});

test('every widget type has its resize handles in the same spots, clear of its content', () => {
  // A metric tile and a chart are both cards, a container is not; the
  // corners and edges sit on the frame regardless, and reach no further in
  // than a card's padding, where the content starts.
  const cells = {
    metric: { col: 1, row: 1, colSpan: 4, rowSpan: 2 },
    chart: { col: 5, row: 1, colSpan: 12, rowSpan: 8 },
    group: { col: 17, row: 1, colSpan: 8, rowSpan: 8 },
  };
  const { container } = render(
    <CanvasDragProvider>
      <CanvasGridSurface
        parentId="root"
        onMove={jest.fn()}
        onSwap={jest.fn()}
        onRemove={jest.fn()}
        childIds={['metric', 'chart', 'group']}
        columns={24}
        gap={16}
        rowUnit={40}
        placements={cells}
        layouts={cells}
        constraints={{}}
        editable
        depth={0}
        onPlace={jest.fn()}
        renderNode={nodeId => <div>{nodeId}</div>}
        isCard={nodeId => nodeId !== 'group'}
      />
    </CanvasDragProvider>,
  );
  const geometry = (nodeId: string) =>
    Array.from(
      container.querySelectorAll<HTMLElement>(
        `[data-node-id="${nodeId}"] .canvas-handle[data-corner], [data-node-id="${nodeId}"] .canvas-handle[data-edge]`,
      ),
    ).map(element => {
      const style = getComputedStyle(element);
      return [
        element.dataset.corner ?? element.dataset.edge,
        style.top,
        style.right,
        style.bottom,
        style.left,
        style.width,
        style.height,
      ].join(' ');
    });

  expect(geometry('metric')).toHaveLength(8);
  expect(geometry('chart')).toEqual(geometry('metric'));
  expect(geometry('group')).toEqual(geometry('metric'));

  const inward = (
    element: HTMLElement,
    side: 'top' | 'left',
    size: 'width' | 'height',
  ) => {
    const style = getComputedStyle(element);
    return parseFloat(style[size]) + parseFloat(style[side]);
  };
  const cardPadding = 4 * CARD_PADDING_UNITS;
  const metric = container.querySelector(
    '[data-node-id="metric"]',
  ) as HTMLElement;
  const nw = metric.querySelector('[data-corner="nw"]') as HTMLElement;
  const west = metric.querySelector('[data-edge="w"]') as HTMLElement;
  expect(inward(nw, 'top', 'height')).toBeLessThan(cardPadding);
  expect(inward(nw, 'left', 'width')).toBeLessThan(cardPadding);
  expect(inward(west, 'left', 'width')).toBeLessThan(cardPadding);
});

test('a widget taller than its cells scrolls rather than spilling over', () => {
  // A table renders every row at its natural height. Without a scroll
  // container it overflows its own box and across whatever is below, while
  // the outline and the handles still mark the box -- which is what made the
  // handles look like they sat in the middle of the table.
  const onPlace = renderSurface({
    renderNode: nodeId => (
      <div style={{ height: 4000 }}>{`tall ${nodeId}`}</div>
    ),
  });

  const content = onPlace.container.querySelector(
    '[data-node-id="kpi"] .canvas-interactive > div',
  ) as HTMLElement;

  expect(getComputedStyle(content).overflow).toBe('auto');
  expect(getComputedStyle(content).height).toBe('100%');
});

test("a widget's own layering cannot escape over the handles", () => {
  // A widget stacks inside its own box. Without that, anything it renders
  // with a high z-index paints over the canvas: an antd table's sticky header
  // sits at columns * 2 + 3, which already beats the handles at three columns
  // and climbs from there, so raising the handles is not a fix.
  const onPlace = renderSurface();
  const content = onPlace.container.querySelector(
    '[data-node-id="kpi"] .canvas-interactive > div',
  ) as HTMLElement;

  expect(getComputedStyle(content).isolation).toBe('isolate');

  // And the handles still sit above that box, as siblings of it.
  const [grip] = handles('Move widget');
  expect(Number(getComputedStyle(grip).zIndex)).toBeGreaterThan(0);
  expect(grip.parentElement).toBe(content.parentElement);
});

test('the handles are not inside the scrolling area', () => {
  // They are siblings of the content, so they stay pinned to the widget's
  // corners instead of scrolling away with it.
  const onPlace = renderSurface();
  const [handle] = corners(onPlace.container, 'se');

  expect(handle.parentElement).toHaveClass('canvas-interactive');
});

test('a widget being dragged is opaque enough to read as lifted', () => {
  // At 0.85 opacity over nothing, the neighbours and the drop outline showed
  // through the dragged widget and it read as sliding underneath them. A
  // widget draws no background of its own, so the lift has to supply one.
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(body, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });

  const item = onPlace.container.querySelector(
    '[data-node-id="kpi"]',
  ) as HTMLElement;
  const style = getComputedStyle(item);

  expect(style.background).not.toBe('');
  expect(style.boxShadow).not.toBe('');
});

test('a widget being dragged follows the pointer by translate, not transform', () => {
  // The lift's `scale` composes after the individual `translate`, so it
  // enlarges the widget without stretching how far it has travelled.
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(body, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });

  const item = onPlace.container.querySelector(
    '[data-node-id="kpi"]',
  ) as HTMLElement;
  expect(item).toHaveStyleRule('translate', `${COL_PITCH * 4}px 0px`);
  expect(item).toHaveStyleRule('scale', '1.02');
  expect(item).not.toHaveStyleRule('transform', expect.anything());
});

test('only the widget being dragged is marked as such', () => {
  // The marker an ancestor's scroll box keys on to stop clipping.
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');
  const item = (nodeId: string) =>
    onPlace.container.querySelector(`[data-node-id="${nodeId}"]`);

  expect(item('kpi')).not.toHaveAttribute('data-dragging');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(body, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(item('kpi')).toHaveAttribute('data-dragging', 'true');
  expect(item('trend')).not.toHaveAttribute('data-dragging');

  pointer(body, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(item('kpi')).not.toHaveAttribute('data-dragging');
});

test('a resize does not unclip the containers around it', () => {
  // The marker makes every ancestor scroll box stop clipping, which is right
  // for a move -- the widget is leaving its container -- and wrong for a
  // resize, where it stays put. Unclipping during a resize lets a scrolling
  // widget render at full height for the length of the gesture: a table
  // spills its rows, and its sticky header, over whatever is below.
  const onPlace = renderSurface();
  const [corner] = corners(onPlace.container, 'se');
  const item = onPlace.container.querySelector('[data-node-id="kpi"]');

  pointer(corner, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(corner, 'pointermove', {
    clientX: COL_PITCH * 3,
    clientY: ROW_PITCH,
  });

  // Really resizing -- the widget has taken the new size -- but nothing is
  // marked as dragged.
  expect(getComputedStyle(item as HTMLElement).gridColumn).toBe('1/span 9');
  expect(item).not.toHaveAttribute('data-dragging');

  pointer(corner, 'pointerup', { clientX: COL_PITCH * 3, clientY: ROW_PITCH });

  expect(onPlace).toHaveBeenCalled();
});

test("a container's scroll box stops clipping while a widget inside it drags", () => {
  // A child dragged towards its container's edge is leaving the container's
  // box. Clipping would cut it off there and grow a scrollbar, which is the
  // opposite of what the gesture means. jsdom does not evaluate `:has()`, so
  // the rule itself is asserted rather than its effect.
  const { container } = render(
    surface(placements, true, jest.fn(), {}, Object.keys(placements)),
  );
  const content = container.querySelector(
    '[data-node-id="kpi"] .canvas-interactive > div',
  ) as HTMLElement;
  // Emotion inserts its rules through the CSSOM rather than as text.
  const rules = Array.from(document.styleSheets)
    .flatMap(sheet => {
      try {
        return Array.from(sheet.cssRules);
      } catch {
        return [];
      }
    })
    .map(rule => rule.cssText)
    .join('\n');

  // Scoped to the content box's own class, so the rule is on the element that
  // does the clipping rather than merely present somewhere.
  const override = rules
    .split('\n')
    .filter(
      rule =>
        rule.includes('data-dragging') &&
        Array.from(content.classList).some(name => rule.includes(`.${name}`)),
    );

  expect(override).not.toHaveLength(0);
  expect(override.join('\n')).toMatch(/overflow:\s*visible/);
});

test('a drag inside a modal the widget opened does not move the widget', () => {
  // React routes a portalled child's events through the component that
  // rendered it, so a press in a modal arrives at the widget's wrapper even
  // though it renders at the document root. Selecting query text in a widget's
  // View query modal would otherwise persist a move of the widget behind it.
  const onPlace = renderSurface({
    renderNode: nodeId => (
      <>
        {`widget ${nodeId}`}
        {createPortal(
          <div data-test={`modal-${nodeId}`}>query text</div>,
          document.body,
        )}
      </>
    ),
  });
  const inModal = screen.getByTestId('modal-kpi');

  // The portal renders outside the grid, so this is not a press on the widget.
  expect(onPlace.container.contains(inModal)).toBe(false);

  pointer(inModal, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(inModal, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });
  pointer(inModal, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(onPlace).not.toHaveBeenCalled();
  // And the grid is still usable afterwards.
  recover(onPlace);
});

test('the preview follows a scroll made without moving the pointer', () => {
  // The release folds the scroll offset in, so the preview has to as well:
  // otherwise the outline shows the pre-scroll cells and the drop saves the
  // scrolled ones, and the widget lands where nothing was ever previewed.
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  // Armed by a pointer move, then scrolled with the pointer held still.
  pointer(handle, 'pointermove', { clientX: 0, clientY: ROW_PITCH });
  const previewRow = () =>
    getComputedStyle(screen.getByTestId('canvas-drop-preview')).gridRow;
  expect(previewRow()).toBe('2/span 4');

  scrollTo(ROW_PITCH * 2);
  fireEvent.scroll(onPlace.container.firstChild as HTMLElement);

  // Two further rows of content have passed under the pointer.
  expect(previewRow()).toBe('4/span 4');

  pointer(handle, 'pointerup', { clientX: 0, clientY: ROW_PITCH });

  // And the drop matches what was previewed.
  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 1,
      row: 4,
      colSpan: 6,
      rowSpan: 4,
    },
    expect.anything(),
  );
});

test('a press held while scrolling is not turned into a drag', () => {
  // Scrolling past a widget with the button down is not a gesture, so an
  // unarmed press must not arm on scroll alone.
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  scrollTo(ROW_PITCH * 4);
  fireEvent.scroll(onPlace.container.firstChild as HTMLElement);

  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();

  pointer(body, 'pointerup', { clientX: 0, clientY: 0 });

  expect(onPlace).not.toHaveBeenCalled();
});

test('the grid cannot shrink while a gesture is running', () => {
  // Dragging a widget up can leave the grid needing fewer rows. Letting it
  // shrink while the view is scrolled near the bottom makes the browser clamp
  // the scroll position, sliding the content under a still pointer -- which
  // feeds back into the preview, since travel is measured against the grid's
  // own position. The drag then fights the user and the page scrolls by
  // itself. The floor holds until the gesture ends.
  const onPlace = renderSurface();
  const surface = screen.getByTestId('canvas-grid-surface');
  Object.defineProperty(surface, 'offsetHeight', {
    configurable: true,
    value: 720,
  });
  const floor = () => getComputedStyle(surface).minHeight;

  expect(floor()).toBe('');

  const [, handle] = handles('Move widget');
  pointer(handle, 'pointerdown', {
    button: 0,
    clientX: 0,
    clientY: ROW_PITCH * 4,
  });
  pointer(handle, 'pointermove', { clientX: 0, clientY: ROW_PITCH * 2 });

  expect(floor()).toBe('720px');
  // And the browser stops correcting the scroll position behind our back:
  // reordering content above the viewport would otherwise make it adjust
  // scrollTop, which moves the grid that travel is measured against.
  expect(getComputedStyle(surface).overflowAnchor).toBe('none');

  pointer(handle, 'pointerup', { clientX: 0, clientY: ROW_PITCH * 2 });

  // Released: the grid is free to settle at whatever the new layout needs,
  // and anchoring goes back to normal.
  expect(floor()).toBe('');
  expect(getComputedStyle(surface).overflowAnchor).not.toBe('none');
  expect(onPlace).toHaveBeenCalled();
});

/** A widget that puts something in whatever chrome node the canvas offers. */
const PortalProbe = () => {
  const chrome = useContext(CanvasWidgetChromeContext);
  return (
    <>
      <span>widget body</span>
      {chrome && createPortal(<button type="button">probe</button>, chrome)}
    </>
  );
};

test('a widget is offered a chrome node beside its content', () => {
  // A widget's content box scrolls, clips and is its own stacking context, so
  // chrome rendered inside it is subject to whatever that widget stacks -- an
  // antd table's sticky header buries a menu at the top right. The canvas
  // offers a node beside that box, as a sibling of the handles.
  const onPlace = renderSurface({ renderNode: () => <PortalProbe /> });

  // Hidden while editing: in a plan the top right belongs to the remove button.
  const [probe] = screen.getAllByRole('button', {
    name: 'probe',
    hidden: true,
  });
  const chrome = probe.parentElement as HTMLElement;
  const wrapper = chrome.parentElement as HTMLElement;

  expect(chrome).toHaveClass('canvas-chrome');
  expect(chrome).not.toBeVisible();
  // Beside the scrolling content, and inside the box the handles are pinned to.
  expect(wrapper).toHaveClass('canvas-interactive');
  expect(getComputedStyle(chrome).pointerEvents).toBe('none');

  const content = onPlace.container.querySelector(
    '[data-node-id="kpi"] .canvas-interactive > div',
  ) as HTMLElement;
  expect(content.contains(probe)).toBe(false);
});

test('scrolling under a held pointer does not arm a drag', () => {
  // The threshold is about what the hand did, not what the content did.
  // Folding the scroll into it means holding a widget and wheel-scrolling a
  // few rows puts the threshold behind you, so the next pixel of pointer
  // movement arms a drag nobody began -- and releasing writes it.
  const onPlace = renderSurface();
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });

  // Several rows of content pass under a still pointer.
  scrollTo(ROW_PITCH * 4);
  fireEvent.scroll(onPlace.container.firstChild as HTMLElement);

  // Then the hand twitches, well inside the threshold.
  pointer(body, 'pointermove', { clientX: 1, clientY: 1 });

  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();

  pointer(body, 'pointerup', { clientX: 1, clientY: 1 });

  expect(onPlace).not.toHaveBeenCalled();
});

test('the preview resolves auto-placed siblings from their stored layouts', () => {
  // The fixture elsewhere passes the same object as both `placements` and
  // `layouts`, so it cannot tell the two apart. They differ for an
  // auto-placed widget: its stored layout has no col/row at all, while its
  // placement is wherever the server put it. Resolving from the placement
  // pins it there, so it would not flow into the row a drag frees up.
  const stacked = {
    first: { col: 1, row: 1, colSpan: 24, rowSpan: 1 },
    second: { col: 1, row: 2, colSpan: 24, rowSpan: 1 },
  };
  const onPlace = jest.fn();
  const { container } = render(
    <CanvasGridSurface
      parentId="root"
      onMove={jest.fn()}
      onSwap={jest.fn()}
      onRemove={jest.fn()}
      childIds={['first', 'second']}
      columns={24}
      gap={16}
      rowUnit={40}
      placements={stacked}
      // Neither has a col or row of its own: the server auto-placed both.
      layouts={{ first: { rowSpan: 1 }, second: { rowSpan: 1 } }}
      constraints={{}}
      editable
      depth={0}
      onPlace={onPlace}
      renderNode={nodeId => <div>{`widget ${nodeId}`}</div>}
    />,
  );

  const rowOfNode = (nodeId: string) =>
    getComputedStyle(
      container.querySelector(`[data-node-id="${nodeId}"]`) as HTMLElement,
    ).gridRow;

  expect(rowOfNode('second')).toBe('2/span 1');

  // Drag the first widget down to row 3, without releasing.
  const [handle] = handles('Move widget');
  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: 0, clientY: ROW_PITCH * 2 });

  // Row 1 is free, and an auto-placed widget flows into it.
  expect(rowOfNode('second')).toBe('1/span 1');
});

test("a nested widget's chrome stays level with its handles", () => {
  // Nested handles clear their container's by moving left, not down, so the
  // grip and the remove button stay centred on the title row and the
  // widget's own menu keeps the top of that same row.
  const nested = renderSurface(underContainerHandles);
  const grip = nested.container.querySelector(
    '[data-test="canvas-drag-handle"]',
  ) as HTMLElement;

  expect(getComputedStyle(grip).top).toBe('4px');
  const rules = Array.from(document.styleSheets)
    .flatMap(sheet => {
      try {
        return Array.from(sheet.cssRules);
      } catch {
        return [];
      }
    })
    .map(rule => rule.cssText)
    .filter(text => text.includes('canvas-widget-controls'));

  expect(rules.join('\n')).toContain('top: 0px');
});

test('every widget shows its edges while a drag is running', () => {
  // A drop target you cannot see is one you cannot aim at, and revealing a
  // widget only once the pointer is near it tells you where it is just as
  // you arrive.
  const onPlace = renderSurface();
  const frame = (nodeId: string) =>
    onPlace.container.querySelector(
      `[data-node-id="${nodeId}"] .canvas-interactive`,
    ) as HTMLElement;
  const hidden = (nodeId: string) =>
    expect(frame(nodeId)).toHaveStyleRule('border', /transparent/, {
      target: '::before',
    });
  const shown = (nodeId: string) =>
    expect(frame(nodeId)).not.toHaveStyleRule('border', /transparent/, {
      target: '::before',
    });

  hidden('trend');

  const [handle] = handles('Move widget');
  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });

  // Including the widgets the pointer is nowhere near.
  shown('trend');

  pointer(handle, 'pointerup', { clientX: 0, clientY: 0 });

  hidden('trend');
});

test('a press that turns out to be a click shows nobody any edges', () => {
  // The boxes are pinned at the press, because that is the last moment the
  // targets are where the user aimed -- but a press on a widget's body is a
  // click until it travels. Calling it a drag at the press flashed every
  // widget's edges, and opened every container's clipping, on a plain click.
  const onPlace = renderSurface();
  const frame = (nodeId: string) =>
    onPlace.container.querySelector(
      `[data-node-id="${nodeId}"] .canvas-interactive`,
    ) as HTMLElement;
  const hidden = (nodeId: string) =>
    expect(frame(nodeId)).toHaveStyleRule('border', /transparent/, {
      target: '::before',
    });
  const shown = (nodeId: string) =>
    expect(frame(nodeId)).not.toHaveStyleRule('border', /transparent/, {
      target: '::before',
    });
  const body = widgetBody(onPlace.container, 'kpi');

  pointer(body, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });

  hidden('trend');

  // Past the threshold it is a drag after all, and now everyone shows them.
  pointer(body, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });

  shown('trend');

  pointer(body, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });

  hidden('trend');
});

test('a resize that grows over a neighbour is not an offer to trade places', () => {
  // Exchanging places is what a *move* onto a widget means. Growing a widget
  // until it covers its neighbour is a resize, and the neighbour should be
  // pushed out of the way, not teleported to the slot this one still holds.
  const onSwap = jest.fn();
  const onPlace = renderSurface({ onSwap });

  // 'kpi' is 4 rows tall at row 1; eight more rows reaches 'trend' at row 9.
  const [corner] = corners(onPlace.container, 'se');
  pointer(corner, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(corner, 'pointermove', { clientX: 0, clientY: ROW_PITCH * 8 });

  // On screen as well as in the write: a swap preview would put 'trend' in
  // row 1, which 'kpi' still occupies, and the release would then write
  // something else.
  expect(rowOf(onPlace.container, 'trend')).not.toContain('1/');

  pointer(corner, 'pointerup', { clientX: 0, clientY: ROW_PITCH * 8 });

  expect(onSwap).not.toHaveBeenCalled();
  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 1,
      row: 1,
      colSpan: 6,
      rowSpan: 12,
    },
    expect.anything(),
  );
});

/**
 * A surface with a real selection around it.
 *
 * The bare `surface()` above deliberately has none -- a grid rendered without
 * a canvas sees the inert default -- so the selection tests bring their own.
 */
function Selectable({
  onPlace,
  renderNode,
}: {
  onPlace?: jest.Mock;
  renderNode?: (nodeId: string) => ReactNode;
}) {
  const selection = useCanvasSelectionState({
    editable: true,
    placements,
  });
  return (
    <CanvasSelectionContext.Provider value={selection}>
      {surface(
        placements,
        true,
        onPlace ?? jest.fn(),
        {},
        Object.keys(placements),
        renderNode,
      )}
    </CanvasSelectionContext.Provider>
  );
}

const pressed = (container: HTMLElement, nodeId: string) =>
  widgetBody(container, nodeId).getAttribute('aria-pressed');

test('clicking a widget selects it, and clicking the canvas lets it go', () => {
  const { container } = render(<Selectable />);

  fireEvent.click(widgetBody(container, 'kpi'));

  expect(pressed(container, 'kpi')).toBe('true');
  expect(pressed(container, 'trend')).toBe('false');
  expect(
    container.querySelector('[data-test="canvas-selected"]'),
  ).toBeInTheDocument();

  // The grid's own space is the canvas's background: a click there is a click
  // on nothing.
  fireEvent.click(
    container.querySelector('[data-test="canvas-grid-surface"]') as HTMLElement,
  );

  expect(pressed(container, 'kpi')).toBe('false');
});

test('a drag is not a click, so it selects nothing on the way past', () => {
  const onPlace = jest.fn();
  const { container } = render(<Selectable onPlace={onPlace} />);

  drag(widgetBody(container, 'kpi'), COL_PITCH * 4, 0);

  expect(onPlace).toHaveBeenCalled();
  expect(pressed(container, 'kpi')).toBe('false');
});

test('a press a control owns selects nothing', () => {
  // Pressing a filter's dropdown is about the filter, not about the widget
  // holding it.
  const { container } = render(
    <Selectable
      renderNode={nodeId =>
        nodeId === 'kpi' ? <button type="button">Pick</button> : <div />
      }
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: 'Pick' }));

  expect(pressed(container, 'kpi')).toBe('false');
});

test("a click inside a widget's modal selects nothing behind it", () => {
  // It renders in a portal outside this subtree, and React routes its clicks
  // through the widget's own handler regardless.
  const { container } = render(
    <Selectable
      renderNode={nodeId =>
        nodeId === 'kpi'
          ? createPortal(
              <button type="button">In the modal</button>,
              document.body,
            )
          : null
      }
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: 'In the modal' }));

  expect(pressed(container, 'kpi')).toBe('false');
});

test('arrow keys move the selected widget, Shift resizes it', () => {
  const onPlace = jest.fn();
  const { container } = render(<Selectable onPlace={onPlace} />);
  const body = widgetBody(container, 'kpi');

  // Nothing selected yet, so the arrows are not about this widget.
  fireEvent.keyDown(body, { key: 'ArrowRight' });
  expect(onPlace).not.toHaveBeenCalled();

  fireEvent.keyDown(body, { key: 'Enter' });
  expect(pressed(container, 'kpi')).toBe('true');

  fireEvent.keyDown(body, { key: 'ArrowRight' });
  expect(onPlace).toHaveBeenCalledWith(
    'kpi',
    {
      col: 2,
      row: 1,
      colSpan: 6,
      rowSpan: 4,
    },
    'keyboard',
  );

  fireEvent.keyDown(body, { key: 'ArrowDown', shiftKey: true });
  expect(onPlace).toHaveBeenLastCalledWith(
    'kpi',
    {
      col: 1,
      row: 1,
      colSpan: 6,
      rowSpan: 5,
    },
    'keyboard',
  );

  fireEvent.keyDown(body, { key: 'Escape' });
  expect(pressed(container, 'kpi')).toBe('false');
});

test('an arrow on the grip commits once, not once per handler', () => {
  // The grip answers the arrows too and does not stop them bubbling, so the
  // widget's own handler has to ignore what it did not receive directly.
  const onPlace = jest.fn();
  const { container } = render(<Selectable onPlace={onPlace} />);
  // Selected, or the widget's own handler would decline anyway and the
  // double commit could not show itself.
  fireEvent.keyDown(widgetBody(container, 'kpi'), { key: 'Enter' });

  fireEvent.keyDown(handles('Move widget')[0], { key: 'ArrowRight' });

  expect(onPlace).toHaveBeenCalledTimes(1);
});

test("a widget's own field keeps its arrow keys", () => {
  const onPlace = jest.fn();
  const { container } = render(
    <Selectable
      onPlace={onPlace}
      renderNode={nodeId => (nodeId === 'kpi' ? <input /> : <div />)}
    />,
  );
  fireEvent.keyDown(widgetBody(container, 'kpi'), { key: 'Enter' });

  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'ArrowRight' });

  expect(onPlace).not.toHaveBeenCalled();
});

test('a shortcut with a modifier belongs to whoever owns it', () => {
  // Cmd/Ctrl+Z is the toolbar's; the widget must not read it as a nudge.
  const onPlace = jest.fn();
  const { container } = render(<Selectable onPlace={onPlace} />);
  const body = widgetBody(container, 'kpi');
  fireEvent.keyDown(body, { key: 'Enter' });

  fireEvent.keyDown(body, { key: 'ArrowRight', metaKey: true });

  expect(onPlace).not.toHaveBeenCalled();
});

test('content that takes its own presses is still a thing you can select', () => {
  // The two layers answer different questions. A chart marks itself so the
  // canvas never reads a press on it as a drag -- its click target is a pixel
  // on a canvas element, with nothing for a selector to match. But its body
  // is the whole widget, so if the marker also made it unselectable there
  // would be nowhere left to click to select it.
  const onPlace = jest.fn();
  const { container } = render(
    <Selectable
      onPlace={onPlace}
      renderNode={nodeId =>
        nodeId === 'kpi' ? (
          <div data-canvas-no-drag aria-label="chart kpi" />
        ) : (
          <div />
        )
      }
    />,
  );
  const chart = screen.getByLabelText('chart kpi');

  pointer(chart, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(chart, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });
  pointer(chart, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(onPlace).not.toHaveBeenCalled();

  fireEvent.click(chart);

  expect(pressed(container, 'kpi')).toBe('true');
});

test('content that consumes a click keeps the selection from moving', () => {
  // The second layer: a widget that turns a click into something of its own
  // -- a cross-filter, say -- stops it, and the canvas never hears it.
  const { container } = render(
    <Selectable
      renderNode={nodeId =>
        nodeId === 'kpi' ? (
          // eslint-disable-next-line jsx-a11y/no-static-element-interactions, jsx-a11y/click-events-have-key-events
          <div
            data-canvas-no-drag
            aria-label="chart kpi"
            onClick={event => event.stopPropagation()}
          />
        ) : (
          <div />
        )
      }
    />,
  );

  fireEvent.click(screen.getByLabelText('chart kpi'));

  expect(pressed(container, 'kpi')).toBe('false');
});

test('an empty container says where its space is, and only while editing', () => {
  // A container with no children is a box of blank space: it takes a drop
  // anywhere inside it and advertises that nowhere.
  const { container, rerender } = render(surface({}, true, jest.fn(), {}, []));

  const hint = () => container.querySelector('[data-test="canvas-empty-drop"]');
  expect(hint()).toBeInTheDocument();
  expect(hint()).toHaveTextContent('Drop a widget here');

  rerender(surface({}, false, jest.fn(), {}, []));

  // On a published canvas there is nothing to drop, so nothing to say.
  expect(hint()).not.toBeInTheDocument();
});

test('a container with widgets in it offers no such invitation', () => {
  const onPlace = renderSurface();

  expect(
    onPlace.container.querySelector('[data-test="canvas-empty-drop"]'),
  ).not.toBeInTheDocument();
});

test('a resize changes the widget itself, not a box drawn beside it', () => {
  // A resize is asking to see a size. Leaving the widget at the size it was
  // and drawing the answer as a dashed rectangle makes you read the outline
  // and imagine the result, when the result is the thing you are pointing at.
  const onPlace = renderSurface();
  const [corner] = corners(onPlace.container, 'se');
  const item = onPlace.container.querySelector(
    '[data-node-id="kpi"]',
  ) as HTMLElement;

  expect(getComputedStyle(item).gridColumn).toBe('1/span 6');

  pointer(corner, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(corner, 'pointermove', { clientX: COL_PITCH * 3, clientY: 0 });

  expect(getComputedStyle(item).gridColumn).toBe('1/span 9');
  // And no second outline of the same cells drawn over it.
  expect(screen.queryByTestId('canvas-drop-preview')).not.toBeInTheDocument();

  pointer(corner, 'pointerup', { clientX: COL_PITCH * 3, clientY: 0 });
});

test('a move still carries the widget rather than re-placing it', () => {
  // The pointer offset is what moves it, so taking the previewed cells too
  // would move it twice -- and the dashed outline is what answers "where
  // would this land" for a gesture whose widget is in the air.
  const onPlace = renderSurface();
  const [handle] = handles('Move widget');
  const item = onPlace.container.querySelector(
    '[data-node-id="kpi"]',
  ) as HTMLElement;

  pointer(handle, 'pointerdown', { button: 0, clientX: 0, clientY: 0 });
  pointer(handle, 'pointermove', { clientX: COL_PITCH * 4, clientY: 0 });

  expect(getComputedStyle(item).gridColumn).toBe('1/span 6');
  expect(screen.getByTestId('canvas-drop-preview')).toBeInTheDocument();

  pointer(handle, 'pointerup', { clientX: COL_PITCH * 4, clientY: 0 });
});

/**
 * The corner case the rule exists for: the one child whose top-right would
 * land on its container's own handles.
 */
const UNDER_THE_HANDLES = { row: 1, col: 19, colSpan: 6 };
const COLUMNS = 24;

test('the child under a bare container’s handles steps clear of them', () => {
  // A container with nothing of its own above its grid starts where this
  // child starts and ends where it ends, so the two clusters would sit on
  // the same spot.
  expect(stepsAside(1, UNDER_THE_HANDLES, COLUMNS)).toBe(true);
});

test('a child of a titled container keeps its handles in its corner', () => {
  // The title holds that strip, so the container's handles are already clear
  // of the grid and stepping the child only strands its own.
  expect(stepsAside(1, UNDER_THE_HANDLES, COLUMNS, true)).toBe(false);
});

test('only the child in the top right steps aside', () => {
  // Short of the last column, or below the first row, there is nothing above
  // to collide with.
  expect(stepsAside(1, { row: 1, col: 1, colSpan: 6 }, COLUMNS)).toBe(false);
  expect(stepsAside(1, { row: 1, col: 13, colSpan: 6 }, COLUMNS)).toBe(false);
  expect(stepsAside(1, { row: 2, col: 19, colSpan: 6 }, COLUMNS)).toBe(false);
});

test('a widget on the root grid never steps aside', () => {
  // Nothing contains it, so there are no handles above it to clear.
  expect(stepsAside(0, UNDER_THE_HANDLES, COLUMNS)).toBe(false);
});

test('a widget can be taken off the canvas', () => {
  // No confirmation: the change is only in the draft, and Undo reverses it.
  const onRemove = jest.fn();
  renderSurface({ editable: true, onRemove });

  screen.getAllByRole('button', { name: 'Remove widget' })[0].click();

  expect(onRemove).toHaveBeenCalledWith('kpi');
});

test('removing a widget does not also select it', () => {
  // The press surface around it selects on click, so the remove control has
  // to own its own: selecting what was just removed would leave the toolbar
  // acting on nothing. It is a button, which is what `OWN_CLICK` matches.
  const onRemove = jest.fn();
  renderSurface({ editable: true, onRemove });

  screen.getAllByRole('button', { name: 'Remove widget' })[0].click();

  expect(screen.queryByTestId('canvas-selected')).not.toBeInTheDocument();
});

test('a published canvas offers nothing to remove', () => {
  // Same canvas for everyone who cannot edit it.
  renderSurface({ editable: false });

  expect(
    screen.queryByRole('button', { name: 'Remove widget' }),
  ).not.toBeInTheDocument();
});

test('a grid publishes the row a container keeps for its own chrome', () => {
  // The server reserves exactly one row above a container's grid
  // (chrome_rows, grown by _fit) and the container clips what does not fit,
  // so a title drawn any taller than this cuts the bottom off the grid's last
  // row. The chrome reads the figure from here rather than carrying a
  // constant of its own, which is what let the two drift apart: a 32px margin
  // plus a heading's line box came to more than the 56px that was kept for
  // it, and every titled group clipped its last row by the difference.
  renderSurface();
  const grid = screen.getByTestId('canvas-grid-surface');

  // One row of 40 plus the 16px gap that would have followed it.
  expect(
    getComputedStyle(grid).getPropertyValue('--canvas-chrome-rows').trim(),
  ).toBe('56px');
});

test('a widget dropped into a stacked grid fills one of its rows', () => {
  const placement = { col: 3, row: 2, colSpan: 6, rowSpan: 4 };
  expect(
    crossGridSpans(
      placement,
      { stacked: false, gap: 16, rowUnit: 40, rowSpan: 4 },
      { stacked: true, columns: 24, gap: 16, rowUnit: 56 },
      { defaultColSpan: 6, defaultRowSpan: 4 },
    ),
  ).toEqual({ col: 1, row: 2, colSpan: 24, rowSpan: 1 });
});

test('a widget dragged out of a stacked grid takes its natural size back', () => {
  const placement = { col: 20, row: 5, colSpan: 24, rowSpan: 1 };
  expect(
    crossGridSpans(
      placement,
      { stacked: true, gap: 16, rowUnit: 56, rowSpan: 1 },
      { stacked: false, columns: 24, gap: 16, rowUnit: 40 },
      { defaultColSpan: 6, defaultRowSpan: 4 },
    ),
  ).toEqual({ col: 19, row: 5, colSpan: 6, rowSpan: 4 });
});

test('without a natural size a widget keeps its height in pixels across row units', () => {
  const placement = { col: 1, row: 1, colSpan: 24, rowSpan: 2 };
  // Two 56px rows and a gap are 128px: three 40px rows with gaps hold them.
  expect(
    crossGridSpans(
      placement,
      { stacked: true, gap: 16, rowUnit: 56, rowSpan: 2 },
      { stacked: false, columns: 24, gap: 16, rowUnit: 40 },
    ),
  ).toEqual({ col: 1, row: 1, colSpan: 24, rowSpan: 3 });
});

test("a widget's pixel height across row units stays within its span limits", () => {
  const placement = { col: 1, row: 1, colSpan: 24, rowSpan: 6 };
  // Six 56px rows would be eight 40px rows, past the widget's maximum.
  expect(
    crossGridSpans(
      placement,
      { stacked: true, gap: 16, rowUnit: 56, rowSpan: 6 },
      { stacked: false, columns: 24, gap: 16, rowUnit: 40 },
      { maxRowSpan: 5, maxColSpan: 12 },
    ),
  ).toEqual({ col: 1, row: 1, colSpan: 12, rowSpan: 5 });
});

test('a move between like grids leaves the placement alone', () => {
  const placement = { col: 2, row: 3, colSpan: 6, rowSpan: 4 };
  expect(
    crossGridSpans(
      placement,
      { stacked: false, gap: 16, rowUnit: 40, rowSpan: 4 },
      { stacked: false, columns: 24, gap: 16, rowUnit: 40 },
      { defaultColSpan: 8, defaultRowSpan: 8 },
    ),
  ).toBe(placement);
});

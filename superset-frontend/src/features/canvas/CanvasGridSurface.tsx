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
 * @fileoverview One grid of a canvas, with drag and resize built in.
 *
 * There is no edit mode: a user who may edit gets a drag grip and a resize
 * corner on each widget, on the canvas as they view it. A user who may not
 * gets the same grid with no handles. Dragging never covers the widget's own
 * surface, so a filter or chart underneath stays clickable.
 *
 * While a move is live the widget follows the pointer, lifted, and a filled
 * block marks the cells it would take; the neighbours slide aside, and on
 * release it slides home (see `motion.ts`). A resize has no block: the widget
 * itself takes the size, so the answer is the thing being pointed at, with a
 * badge naming the size in cells. Either way, releasing persists exactly what
 * was shown.
 *
 * What a drop *means* is not decided here. `dragStates.ts` reads the gesture
 * -- a plain drop, a trade of places, or nothing -- and settles the grid for
 * its answer; this file asks it the same question while the pointer moves and
 * again on release, which is what makes the second sentence above true rather
 * than merely intended.
 */

import {
  PointerEvent as ReactPointerEvent,
  MouseEvent as ReactMouseEvent,
  KeyboardEvent as ReactKeyboardEvent,
  ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  css,
  styled,
  SupersetTheme,
  useTheme,
} from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import { Icons, Tooltip } from '@superset-ui/core/components';
import ChangeTag from './ChangeTag';
import type {
  DraftChange,
  GestureKind,
  GridLayout,
  GridPlacement,
  SpanConstraints,
} from './types';
import {
  exactDelta,
  GridMetrics,
  type GridDelta,
  gridDelta,
  gridPitch,
  movedPlacement,
  NO_DELTA,
  placementAt,
  alignmentGuides,
  type AlignmentGuide,
  RESIZE_CORNERS,
  RESIZE_EDGES,
  type ResizeCorner,
  type ResizeEdge,
  type ResizeHandle,
  resizedPlacement,
  samePlacement,
} from './gridGeometry';
import {
  clampRows,
  insertIndex,
  previewGrid,
  resolveGrid,
  withRoom,
} from './resolveGrid';
import { autoScrollStep, useFlip } from './motion';
import {
  type Aim,
  changesAnything,
  chooseDrop,
  type GridState,
} from './dragStates';
import type { LayoutGesture } from './useCanvasLayout';
import { scrollerOf, useCanvasDrag } from './useCanvasDrag';
import { CanvasWidgetChromeContext, CARD_PADDING_UNITS } from './widgetChrome';
import { useCanvasSelection } from './useCanvasSelection';

interface Gesture {
  nodeId: string;
  kind: GestureKind;
  pointerId: number;
  startX: number;
  startY: number;
  /**
   * Where the grid sat in the viewport when the widget was grabbed.
   *
   * Pointer coordinates are relative to the viewport, so scrolling
   * mid-gesture moves the content under a still pointer and the drag would
   * report no movement at all. The grid's own position is what this measures
   * against rather than the page's scroll offset: the canvas does not
   * necessarily scroll the window -- with the chat panel open the shell is
   * locked and the content scrolls inside it -- and the grid's rect moves for
   * any scrolling ancestor, the window included.
   */
  startLeft: number;
  startTop: number;
  dx: number;
  dy: number;
  /**
   * Where the pointer was last seen. Scrolling moves the content without
   * moving the pointer, so recomputing then needs the position it held.
   */
  lastX: number;
  lastY: number;
  /**
   * Where the widget sat when it was grabbed. The gesture resolves against
   * this, not against the current placement: a write landing mid-gesture (a
   * sibling's drop pushing this one down, or a draft poll) would otherwise
   * move the ground under the pointer and persist the drop relative to a row
   * the user never aimed at.
   */
  origin: GridPlacement;
  /**
   * Whether this gesture is actually dragging yet. One begun on a handle is
   * armed at once; one begun on the widget body waits until the pointer has
   * travelled `DRAG_THRESHOLD`, so a press that turns out to be a click
   * reaches the widget underneath instead of nudging it.
   */
  armed: boolean;
  /**
   * The element the press landed on, so a gesture that arms later can take
   * the pointer from it. Held rather than looked up when it arms: by then the
   * pointer may be over something else entirely.
   */
  capture: HTMLElement;
  /**
   * Where inside the widget it was grabbed, in pixels. A drop into another
   * grid lands the widget relative to this, so it keeps its hold on the
   * pointer instead of jumping its own corner under it.
   */
  grabX: number;
  grabY: number;
  /** For a resize, the corner or edge being dragged; the opposite stays put. */
  corner: ResizeHandle;
  /** The grid's height when it was grabbed; see `Grid`'s `heldHeight`. */
  heldHeight: number;
  /**
   * Whether the pointer has carried a move off the canvas. Nothing is
   * previewed there, and a release there abandons the gesture rather than
   * dropping the widget wherever the nearest cell happens to be.
   */
  astray: boolean;
}

/** Pixels of travel before a press on a widget body becomes a drag. */
const DRAG_THRESHOLD = 4;

/** How near the edge of the scrolling view a drag has to come to scroll it. */
const AUTO_SCROLL_MARGIN = 48;
/** The most a drag scrolls the view by per frame, at the very edge. */
const AUTO_SCROLL_MAX = 24;

/** How large a carried widget draws, to read as lifted off the page. */
const LIFT_SCALE = 1.02;

/** The pointer for each resize handle, so the page shows it for the whole
 * gesture and not only while the pointer is over the handle. */
const RESIZE_CURSORS: Record<ResizeHandle, string> = {
  nw: 'nwse-resize',
  se: 'nwse-resize',
  ne: 'nesw-resize',
  sw: 'nesw-resize',
  n: 'ns-resize',
  s: 'ns-resize',
  e: 'ew-resize',
  w: 'ew-resize',
};

/** What each arrow key asks for, in whole cells. */
const ARROW_STEPS: Record<string, GridDelta> = {
  ArrowLeft: { cols: -1, rows: 0 },
  ArrowRight: { cols: 1, rows: 0 },
  ArrowUp: { cols: 0, rows: -1 },
  ArrowDown: { cols: 0, rows: 1 },
};

/**
 * Presses already claimed by a grid, so one that bubbles through nested grids
 * starts exactly one gesture: the innermost grid's.
 */
const claimedPresses = new WeakSet<Event>();

/**
 * Controls whose press and whose click are both their own: a form control, a
 * slider, a link, a button. Pressing one is about the control, and so is
 * clicking it -- neither moves the widget holding it, and neither selects it.
 */
const CONTROLS = [
  'input',
  'textarea',
  'select',
  'button',
  'a[href]',
  '[role="slider"]',
  /*
   * A button inside the widget, but never the widget's own press surface,
   * which is itself a button so it can be selected and reached by keyboard.
   * `closest` would match it from any press within it -- and `contains`
   * counts an element as containing itself -- so without the exclusion every
   * press on a body would be read as a control's and body drag would quietly
   * stop working, leaving only the handles.
   */
  '[role="button"]:not([data-canvas-selectable])',
  '[contenteditable=""]',
  '[contenteditable="true"]',
  '[role="scrollbar"]',
];

/** A control's click is its own, so it is not also a selection. */
const OWN_CLICK = CONTROLS.join(',');

/**
 * What a press must not be read as a drag on, which is the controls plus two
 * more: something the page itself drags, and anything a widget has opted out
 * with `data-canvas-no-drag`.
 *
 * Wider than `OWN_CLICK` on purpose. A chart marks itself, because its click
 * target is a pixel on a canvas element with nothing for a selector to match
 * -- but its body *is* the whole widget, so if the marker also stopped it
 * being selected there would be nowhere left to click. A widget that means to
 * consume the click as well stops the click itself.
 */
const OWN_GESTURE = [
  ...CONTROLS,
  '[draggable="true"]',
  '[data-canvas-no-drag]',
].join(',');

/**
 * Whether a press landed on a scrollbar rather than inside the content.
 *
 * A scrollbar belongs to the element it scrolls and dragging it scrolls, so a
 * widget tall enough to scroll -- a table, usually -- would otherwise be
 * impossible to scroll by hand in a plan. `clientWidth`/`clientHeight` stop
 * short of the scrollbar, so a press past either is on it; the comparison is
 * skipped for an element that isn't overflowing, which has no scrollbar to
 * press. A left-hand scrollbar (RTL) is not detected.
 */
const onScrollbar = (
  target: Element,
  clientX: number,
  clientY: number,
): boolean => {
  const box = target.getBoundingClientRect();
  return (
    (target.scrollHeight > target.clientHeight &&
      clientX > box.left + target.clientWidth) ||
    (target.scrollWidth > target.clientWidth &&
      clientY > box.top + target.clientHeight)
  );
};

/**
 * Whether something inside the widget owns this event, so the grid doesn't.
 *
 * `selector` says which question is being asked: `OWN_GESTURE` for a press
 * that must not become a drag, `OWN_CLICK` for a click that must not become a
 * selection. They are not the same set.
 */
const ownedBy = (
  event: ReactMouseEvent<HTMLElement>,
  selector: string,
): boolean => {
  const { target } = event;
  if (!(target instanceof Element)) return false;
  const owner = target.closest(selector);
  // Bounded to this widget: a control that happens to sit above the grid in
  // the page isn't what the press landed on.
  return (
    (owner !== null && event.currentTarget.contains(owner)) ||
    onScrollbar(target, event.clientX, event.clientY)
  );
};

/**
 * A gesture's movement across the grid, scrolling included.
 *
 * `left`/`top` are where the grid sits in the viewport now. Content scrolling
 * under a still pointer moves the grid's rect, and the widget has travelled by
 * that much relative to the grid even though the pointer has not moved.
 */
const travelled = (
  gesture: Gesture,
  clientX: number,
  clientY: number,
  left: number,
  top: number,
) => ({
  dx: clientX - gesture.startX - (left - gesture.startLeft),
  dy: clientY - gesture.startY - (top - gesture.startTop),
});

/**
 * What an empty container shows instead of nothing.
 *
 * A container with no children is a box of blank space: it accepts a drop
 * anywhere inside it, and says so nowhere. Absolute rather than a grid cell,
 * so it covers the container's whole area however many rows that is.
 */
const EmptyDrop = styled.div<{ $active: boolean }>`
  ${({ theme, $active }) => css`
    position: absolute;
    inset: 0;
    pointer-events: none;
    display: flex;
    align-items: center;
    justify-content: center;
    border-radius: ${theme.borderRadius}px;
    border: 1px dashed
      ${$active ? theme.colorPrimary : theme.colorBorderSecondary};
    background: ${$active ? theme.colorPrimaryBg : 'transparent'};
    color: ${$active ? theme.colorPrimary : theme.colorTextTertiary};
    transition: background ${theme.motionDurationMid};
  `}
`;

const Grid = styled.div<GridMetrics & { heldHeight?: number; $fill?: boolean }>`
  display: grid;
  /* So an empty container's invitation can cover it. Safe: the handles and a
     widget's controls anchor to their own cell, which is positioned. */
  position: relative;
  /*
   * Inside a container, the grid takes the room the container has left after
   * its own chrome, rather than only the rows its children fill. That is what
   * makes the empty space below them part of the grid -- to drop into, and to
   * measure the real row count from.
   */
  ${({ $fill }) => $fill && 'flex: 1 1 auto; min-height: 0;'}
  grid-template-columns: repeat(${({ columns }) => columns}, minmax(0, 1fr));
  grid-auto-rows: ${({ rowUnit }) => rowUnit}px;
  row-gap: ${({ gap }) => gap}px;
  /* Shrinks in a grid too narrow for its gaps; see \`columnGap\`. */
  column-gap: min(
    ${({ gap }) => gap}px,
    calc(100% / ${({ columns }) => columns * 2})
  );
  /*
   * One row of this grid, gap included: what a container that draws chrome
   * above its grid has to fit that chrome into.
   *
   * The server keeps exactly this much room for it: chrome_rows grows the
   * container by a row (_fit, validation.py) -- and the container clips, so
   * chrome any taller than this cuts the bottom off the grid's last row. The
   * two numbers have to be the same number, so the chrome reads it from here
   * rather than being given a constant that a change to either of these, or
   * to the heading's own type scale, would quietly invalidate.
   */
  --canvas-chrome-rows: ${({ rowUnit, gap }) => rowUnit + gap}px;
  /*
   * Held at the height it had when the gesture started, for as long as the
   * gesture lasts.
   *
   * The preview reflows the grid on every move, and dragging a widget up can
   * leave it needing fewer rows. Shrinking it while the view is scrolled near
   * the bottom makes the browser clamp the scroll position, which slides the
   * content under a still pointer -- and since travel is measured against the
   * grid's own position, that feeds straight back into the preview, which
   * reflows again. The result is a drag that fights the user, visible as the
   * page scrolling by itself. A floor costs nothing: the grid may still grow,
   * which is what dragging past the end needs.
   */
  ${({ heldHeight }) =>
    heldHeight &&
    `
    min-height: ${heldHeight}px;
    /*
     * And the browser keeps its hands off the scroll position.
     *
     * Scroll anchoring adjusts scrollTop when content above the viewport
     * changes size, to hold the visible part steady. Dragging a widget
     * upwards reorders everything above it on every move, so the browser
     * corrects the scroll, which moves the grid, which is what travel is
     * measured against -- so the preview moves, which reflows again. The
     * drag runs away on its own, and only once the target is off-screen,
     * because that is when there is anything above to anchor to.
     */
    overflow-anchor: none;
  `}
`;

const GridItem = styled.div<{
  placement?: GridPlacement;
  dragging?: boolean;
  offset?: { x: number; y: number };
}>`
  ${({ theme, placement, dragging, offset }) => css`
    min-width: 0;
    min-height: 0;
    position: relative;
    ${
      placement &&
      css`
        grid-column: ${placement.col} / span ${placement.colSpan};
        grid-row: ${placement.row} / span ${placement.rowSpan};
      `
    }
    /*
     * Picked up and put down with a little motion, not a cut. translate is
     * not on the list: while carried it follows the pointer, and a slide
     * home after a drop is driven inline by useFlip.
     */
    transition:
      scale ${theme.motionDurationMid} ${theme.motionEaseOut},
      box-shadow ${theme.motionDurationMid} ${theme.motionEaseOut},
      opacity ${theme.motionDurationMid} ${theme.motionEaseOut};
    ${
      dragging &&
      offset &&
      css`
        /* Follow the pointer without reflowing the grid under it. */
        translate: ${offset.x}px ${offset.y}px;
        /* Slightly larger than its cell: lifted off the page, in the hand. */
        scale: ${LIFT_SCALE};
        will-change: translate, scale;
        z-index: 2;
        opacity: 0.85;
        cursor: grabbing;
        /*
         * A widget draws no background of its own, so at less than full
         * opacity the neighbours and the drop outline show through the one
         * being dragged and it reads as sliding underneath them. The fill and
         * the shadow are what make it read as lifted.
         */
        background: ${theme.colorBgContainer};
        box-shadow: ${theme.boxShadowSecondary};
        border-radius: ${theme.borderRadius}px;
      `
    }
  `}
`;

/**
 * The size a widget is being resized to, in cells, beside the hand: the
 * outline shows the size, this names it.
 */
const SizeBadge = styled.div`
  ${({ theme }) => css`
    position: absolute;
    right: ${theme.sizeUnit * 2}px;
    bottom: ${theme.sizeUnit * 2}px;
    z-index: 3;
    padding: 0 ${theme.sizeUnit * 2}px;
    line-height: ${theme.sizeUnit * 6}px;
    font-size: ${theme.fontSizeSM}px;
    font-variant-numeric: tabular-nums;
    color: ${theme.colorTextSecondary};
    background: ${theme.colorBgElevated};
    border-radius: ${theme.borderRadiusSM}px;
    box-shadow: ${theme.boxShadowTertiary};
    pointer-events: none;
  `}
`;

/**
 * Where the widget being dragged will land. No error state: the neighbours
 * are already rendered where they will end up, so an overlap shows as them
 * moving aside rather than as a warning colour here.
 */
const DropPreview = styled.div<{ placement: GridPlacement }>`
  ${({ theme, placement }) => css`
    grid-column: ${placement.col} / span ${placement.colSpan};
    grid-row: ${placement.row} / span ${placement.rowSpan};
    /* A quiet filled block, not a warning: it is the widget's shadow on the
       page, and it slides between cells like the neighbours do. */
    border: 1px solid ${theme.colorPrimaryBorder};
    border-radius: ${theme.borderRadius}px;
    background: ${theme.colorPrimaryBg};
    pointer-events: none;
    z-index: 1;
  `}
`;

/**
 * A thin line where the dragged widget's edge meets a neighbour's, laid on
 * the grid line itself: the start edge sits on the start of its track, the
 * end edge on the end of the track before it.
 */
const Guide = styled.div<{ guide: AlignmentGuide }>`
  ${({ theme, guide }) => {
    const { axis, edge, line, from, to } = guide;
    const track = edge === 'start' ? line : line - 1;
    const place = edge === 'start' ? 'start' : 'end';
    return css`
      ${axis === 'x' ? 'grid-column' : 'grid-row'}: ${track} / span 1;
      ${axis === 'x' ? 'grid-row' : 'grid-column'}: ${from} / ${to};
      ${axis === 'x' ? 'justify-self' : 'align-self'}: ${place};
      ${axis === 'x' ? 'width' : 'height'}: 0;
      ${axis === 'x' ? 'border-left' : 'border-top'}: ${theme.lineWidth}px solid
        ${theme.colorPrimary};
      pointer-events: none;
      z-index: 1;
    `;
  }}
`;

/**
 * Wraps a widget so its handles can sit on top of it. The handles stay hidden
 * until the pointer is over the widget or a handle has focus, so a canvas at
 * rest looks the same whether or not the user may edit it.
 *
 * Only the innermost hovered widget shows its handles and its outline:
 * `:hover` matches every ancestor, so a container would otherwise light up
 * alongside whichever of its children the pointer is actually over.
 */
const Interactive = styled.div<{
  showBounds?: boolean;
  $destination?: boolean;
  $editable?: boolean;
}>`
  ${({ theme, showBounds, $destination, $editable }) => css`
    height: 100%;
    position: relative;
    border-radius: ${theme.borderRadius}px;

    /*
     * The widget's frame: 2 units outside its box, in the grid's gap, so it
     * doesn't sit on the content's edge. A box of its own rather than an
     * outline with an offset, which would round its corners by the offset too
     * and leave the square resize corners off its curve.
     */
    &::before {
      content: '';
      position: absolute;
      inset: -${theme.sizeUnit * 2}px;
      border: 1px solid transparent;
      border-radius: ${theme.borderRadius}px;
      pointer-events: none;
      transition: border-color ${theme.motionDurationMid};
    }

    ${
      showBounds &&
      css`
        /*
       * Every widget shows its edges while a drag is running, containers
       * included. A drop target you cannot see is one you cannot aim at, and
       * revealing a widget only once the pointer is near it tells you where
       * it is just as you arrive.
       *
       * The container the widget would land in says so louder: "where could
       * this go" and "where is it going" are different questions, and the
       * second one has one answer.
       */
        &::before {
          border: ${
            $destination
              ? `2px solid ${theme.colorPrimary}`
              : `1px solid ${theme.colorBorder}`
          };
        }
      `
    }

    /*
     * Selected is the same as hovered, for as long as it is selected: the
     * grip, the four corners and the widget's own controls stay where they
     * can be seen and aimed at, rather than only while the pointer happens
     * to be over them.
     */
    &[aria-pressed='true'] > .canvas-handle {
      opacity: 1;
      pointer-events: auto;
    }

    /* Chrome is only made visible, never clickable as a whole: the layer is
       transparent to the pointer on purpose, and what it holds takes its own
       presses. */
    &[aria-pressed='true'] > .canvas-chrome {
      opacity: 1;
    }

    /* Direct children only: hovering a container must not reveal the
       handles of every widget nested inside it. */
    & > .canvas-handle {
      opacity: 0;
      /*
       * Transparent is not absent: without this a hidden handle still wins
       * the hit test over whatever it happens to sit above.
       */
      pointer-events: none;
      transition: opacity ${theme.motionDurationMid};
    }

    /* Borderless widgets (a metric tile, say) otherwise give no clue which
       widget the handles belong to. Primary rather than a border grey, which
       all but vanishes against a light page. Only while editing: there are no
       handles on a published canvas, so nothing for the frame to explain. */
    ${
      $editable &&
      css`
        &:hover:not(:has(.canvas-interactive:hover))::before {
          border-color: ${theme.colorPrimaryBorderHover};
        }
      `
    }

    &:hover:not(:has(.canvas-interactive:hover)) > .canvas-handle,
    & > .canvas-handle:focus-visible {
      opacity: 1;
      pointer-events: auto;
    }

    /* A widget's own chrome appears on the same terms as the handles, and
       stays while its menu is open. */
    & > .canvas-chrome {
      opacity: 0;
      transition: opacity ${theme.motionDurationMid};
    }

    &:hover:not(:has(.canvas-interactive:hover)) > .canvas-chrome,
    & > .canvas-chrome:focus-within,
    & > .canvas-chrome:has(.ant-dropdown-open) {
      opacity: 1;
    }
  `}
`;

/**
 * Whether a widget's handles have a container's handles to clear.
 *
 * Only the child sitting under them does. A container's handles are in the
 * top right of its box, and a bare container's box begins where its first
 * row of children does and ends at its last column -- so a child in that
 * row, reaching the container's last column, would paint over them and make
 * the container ungrabbable. Every other child has nothing to clear, and
 * stepping it anyway would strand its handles for no reason.
 *
 * `chromeAbove` says the container draws something of its own over that strip,
 * such as a group's title. Its handles then sit in that chrome rather than on
 * its first row, so no child has anything to clear.
 */
export const stepsAside = (
  depth: number,
  placement: { row: number; col: number; colSpan: number } | undefined,
  columns: number,
  chromeAbove = false,
): boolean =>
  !chromeAbove &&
  depth > 0 &&
  placement !== undefined &&
  placement.row === 1 &&
  placement.col + placement.colSpan - 1 === columns;

/**
 * The widget itself, kept inside the cells it was given.
 *
 * A widget renders at its natural height — a table with every row, say — so
 * without this it spills past its own box and over whatever is below. The
 * handles are siblings rather than children, so they stay pinned to the box
 * while the content scrolls behind them.
 */
const Content = styled.div<{ editable: boolean; overflow: string }>`
  ${({ theme, editable, overflow }) => css`
    height: 100%;
    overflow: ${overflow};
    /* A child's hover outline and selection sit 2 units outside its box. */
    overflow-clip-margin: ${theme.sizeUnit * 2}px;
    /*
     * A stacking context of its own, so a widget's internal layering stays
     * inside it rather than competing with the canvas. An antd table's
     * sticky header sits at columns * 2 + 3 -- nine for three columns, and
     * higher with every column it gains -- so it would otherwise paint over
     * the handles and the drop outline, which sit at 3 and 1 and cannot
     * outbid a number with no ceiling. Isolated, the header can only reach
     * the top of this box.
     */
    isolation: isolate;
    ${
      editable &&
      css`
        /*
       * Dragging across text would otherwise select it and move the widget at
       * once. In a plan the drag wins -- arranging is what a plan is for --
       * and the published canvas selects normally.
       */
        user-select: none;

        /*
         * While a widget inside this one is being *moved*, stop clipping. A
         * child dragged towards the edge of its container is leaving the
         * container's box, and scrolling it back into view is the opposite of
         * what the gesture means -- it would cut the widget off at the edge
         * and grow a scrollbar. Only an ancestor matches: the dragged widget's
         * own content does not contain its grid cell.
         *
         * A resize is not a move: the widget stays inside its container, so
         * unclipping gains nothing and costs plenty. Dropping the clip makes
         * every scrolling widget inside render at its full height for the
         * length of the gesture, which for a table means its rows -- and its
         * sticky header -- spilling out over whatever is below.
         */
        &:has([data-dragging='true']) {
          overflow: visible;
        }
      `
    }
  `}
`;

/**
 * The handles: a cluster in the widget's top-right corner, where nothing of
 * the widget's is while editing. Each is HANDLE_SIZE_UNITS square, centred on
 * a title row HANDLE_ROW_UNITS tall; the remove button sits
 * HANDLE_INSET_UNITS in from the right edge, the grip a HANDLE_GAP_UNITS gap
 * left of it, the widget's menu left of the grip, and the change mark left
 * of them all.
 */
const HANDLE_SIZE_UNITS = 6;
const HANDLE_INSET_UNITS = 4;
const HANDLE_GAP_UNITS = 1;
const HANDLE_ROW_UNITS = 8;
const GRIP_RIGHT_UNITS =
  HANDLE_INSET_UNITS + HANDLE_SIZE_UNITS + HANDLE_GAP_UNITS;
const MENU_RIGHT_UNITS =
  GRIP_RIGHT_UNITS + HANDLE_SIZE_UNITS + HANDLE_GAP_UNITS;
/** WidgetMenu's button. */
const MENU_SIZE_UNITS = 8;
const MARK_RIGHT_UNITS = MENU_RIGHT_UNITS + MENU_SIZE_UNITS + 2;
/** How far a child's cluster moves left of its container's; see stepsAside. */
const HANDLE_STEP_UNITS = 2 * (HANDLE_SIZE_UNITS + HANDLE_GAP_UNITS);

/**
 * Where a widget's own controls go: over the widget, outside the box its
 * content scrolls in.
 *
 * Transparent to the pointer, so it does not shadow the widget beneath it;
 * what it holds takes presses for itself.
 */
const Chrome = styled.div<{
  offset: number;
  editable: boolean;
  shift: number;
  depth: number;
}>`
  ${({ theme, offset, editable, shift, depth }) => css`
    position: absolute;
    inset: 0;
    pointer-events: none;

    .canvas-widget-controls {
      position: absolute;
      /*
       * The same step down the handles take, so the controls stay level with
       * the grip at every depth. Nested, the grip moves clear of the grip of
       * the container around it; leaving the menu behind splits what should
       * read as one row.
       */
      top: ${offset}px;
      /*
       * Clear of the widget's right edge, where both the resize handle and a
       * scrollbar live, and level with the grip's inset on the left. See
       * WithQuery, which uses the same inset when it renders in place. In a
       * draft the handles hold the top right, so the menu sits left of them,
       * but never past the widget's left edge: on a widget too narrow for
       * the whole row it would paint over, and take presses from, the
       * neighbour.
       */
      right: min(
        ${
          editable
            ? theme.sizeUnit * MENU_RIGHT_UNITS + shift
            : theme.sizeUnit * 4
        }px,
        calc(100% - ${theme.sizeUnit * MENU_SIZE_UNITS}px)
      );
      /* Over the change mark of the container around it, as the handles are. */
      z-index: ${3 + depth};
      pointer-events: auto;
    }

    /* Over the end of the title row, on a backdrop the title cannot show
       through. */
    && .canvas-widget-controls.ant-btn {
      background: ${theme.colorBgElevated};
      border-radius: ${theme.borderRadiusSM}px;
      box-shadow: ${theme.boxShadowTertiary};
    }
  `}
`;

/**
 * What a widget's box does with anything that does not fit.
 *
 * An ordinary widget renders at its natural height -- a table with every row
 * -- and scrolls. A container does not: what it holds is placed in its own
 * grid, bounded by the container's rows, so there is nothing below to scroll
 * to, and a scrollbar inside a group reads as a widget with more in it, which
 * is never true. While a drag is running it does not clip either: a widget on
 * its way out of a container is over it, not in it, and cutting it in half at
 * the border hides the thing being aimed.
 */
/**
 * The spans a widget takes when it lands on a grid laid out differently
 * from the one it came from. Into a stacked grid it fills a row; out of
 * one, or between grids with different row heights, it takes its natural
 * size when the server told it, else keeps its height in pixels. Between
 * like grids the placement is left as it is.
 */
export function crossGridSpans(
  placement: GridPlacement,
  from: { stacked: boolean; gap: number; rowUnit: number; rowSpan: number },
  to: { stacked: boolean; columns: number; gap: number; rowUnit: number },
  natural?: SpanConstraints,
): GridPlacement {
  if (to.stacked) {
    return { ...placement, col: 1, colSpan: to.columns, rowSpan: 1 };
  }
  if (!from.stacked && from.rowUnit === to.rowUnit) return placement;
  const pixels = from.rowSpan * (from.rowUnit + from.gap) - from.gap;
  const rowSpan = clampRows(
    natural?.defaultRowSpan ??
      Math.max(1, Math.ceil((pixels + to.gap) / (to.rowUnit + to.gap))),
    natural,
  );
  const maxColSpan = Math.min(to.columns, natural?.maxColSpan ?? to.columns);
  const colSpan = Math.max(
    Math.min(natural?.defaultColSpan ?? placement.colSpan, maxColSpan),
    Math.min(natural?.minColSpan ?? 1, maxColSpan),
  );
  return {
    ...placement,
    col: Math.min(placement.col, Math.max(1, to.columns - colSpan + 1)),
    colSpan,
    rowSpan,
  };
}

export const overflowFor = (container: boolean, dragging: boolean): string => {
  if (!container) return 'auto';
  // Clipped rather than hidden, so the clip margin below can leave its
  // children's outlines room in the gap around them.
  return dragging ? 'visible' : 'clip';
};

/**
 * A widget's content, and the node its chrome renders into.
 *
 * The two are siblings so chrome escapes the content's scrolling, clipping
 * and stacking; see `CanvasWidgetChromeContext`.
 */
function WidgetBody({
  editable,
  offset,
  shift,
  depth,
  overflow,
  children,
}: {
  editable: boolean;
  /** Where the handles sit, so the chrome can sit level with them. */
  offset: number;
  /** How far the handles step aside; see `stepsAside`. */
  shift: number;
  /** How deeply the widget is nested, for its controls to stack as its handles do. */
  depth: number;
  /** How this widget's box treats what does not fit; see `overflowFor`. */
  overflow: string;
  children: ReactNode;
}) {
  const [chrome, setChrome] = useState<HTMLDivElement | null>(null);
  return (
    <>
      <Content
        className="canvas-content"
        editable={editable}
        overflow={overflow}
      >
        <CanvasWidgetChromeContext.Provider value={chrome}>
          {children}
        </CanvasWidgetChromeContext.Provider>
      </Content>
      <Chrome
        ref={setChrome}
        className="canvas-chrome"
        offset={offset}
        editable={editable}
        shift={shift}
        depth={depth}
      />
    </>
  );
}

/**
 * The mark on the selected widget.
 *
 * A sibling of the content rather than an outline on the box around it: the
 * content sets `isolation: isolate`, so anything it stacks internally paints
 * after its parent's outline, and a chart's canvas or a table's sticky header
 * would draw straight over it. An inset shadow takes no space, so selecting a
 * widget moves nothing on screen.
 */
const Selected = styled.div<{ depth: number }>`
  ${({ theme, depth }) => css`
    position: absolute;
    /* On the hover outline's line, out in the grid's gap. */
    inset: -${theme.sizeUnit * 2}px;
    pointer-events: none;
    border-radius: ${theme.borderRadius}px;
    box-shadow: inset 0 0 0 2px ${theme.colorPrimary};
    /* The same ladder the handles climb, so the innermost selection wins a
       shared edge. */
    z-index: ${3 + depth};
  `}
`;

/**
 * Takes a widget off the canvas.
 *
 * Beside the widget's own controls rather than with the grip: the grip is the
 * one thing on the left, and a destructive control sitting under the pointer
 * on the way to it would be too easy to hit. No confirmation, because the
 * change is only in the draft and Undo in the banner reverses it.
 */
/**
 * The backdrop every handle sits on. The handles float over the widget's
 * title row, which reserves no room for them, so each one carries an opaque
 * pill of the page's elevated surface that the title cannot show through.
 */
const pill = (theme: SupersetTheme) => css`
  background: ${theme.colorBgElevated};
  border-radius: ${theme.borderRadiusSM}px;
  box-shadow: ${theme.boxShadowTertiary};
`;

/**
 * What the grip and the remove button share; `shift` is the step-aside and
 * `rowTop` where the title row the handles centre on starts.
 */
const handle = (
  theme: SupersetTheme,
  depth: number,
  right: number,
  rowTop: number,
) => css`
  position: absolute;
  top: ${
    rowTop + (theme.sizeUnit * (HANDLE_ROW_UNITS - HANDLE_SIZE_UNITS)) / 2
  }px;
  right: ${right}px;
  /* Deeper handles above shallower ones: the innermost wins a shared spot. */
  z-index: ${3 + depth};
  display: flex;
  align-items: center;
  justify-content: center;
  width: ${theme.sizeUnit * HANDLE_SIZE_UNITS}px;
  height: ${theme.sizeUnit * HANDLE_SIZE_UNITS}px;
  padding: 0;
  border: none;
  ${pill(theme)}
  color: ${theme.colorTextSecondary};
`;

type HandleProps = { depth: number; shift: number; rowTop: number };

const Remove = styled.button<HandleProps>`
  ${({ theme, depth, shift, rowTop }) => css`
    ${handle(theme, depth, theme.sizeUnit * HANDLE_INSET_UNITS + shift, rowTop)}
    cursor: pointer;

    &:hover {
      color: ${theme.colorError};
    }
  `}
`;

const Grip = styled.button<HandleProps>`
  ${({ theme, depth, shift, rowTop }) => css`
    ${handle(theme, depth, theme.sizeUnit * GRIP_RIGHT_UNITS + shift, rowTop)}
    cursor: grab;
    touch-action: none;

    &:active {
      cursor: grabbing;
    }
  `}
`;

/**
 * What just happened to a widget in the draft: its change mark, left of the
 * handles in the widget's top right. Always shown, unlike the handles: the
 * marks are what a reader of a draft scans for. It takes no presses, so the
 * widget under it still does.
 */
const Mark = styled.div<HandleProps>`
  ${({ theme, depth, shift, rowTop }) => css`
    position: absolute;
    top: ${rowTop}px;
    right: ${theme.sizeUnit * MARK_RIGHT_UNITS + shift}px;
    /* Under the handles: a hovered child's grip or remove button wins. */
    z-index: ${2 + depth};
    display: flex;
    align-items: center;
    height: ${theme.sizeUnit * HANDLE_ROW_UNITS}px;
    pointer-events: none;

    .ant-tag {
      margin: 0;
      ${pill(theme)}
    }
  `}
`;

/** A corner handle's side, in size units. */
const CORNER_UNITS = 5;

/** Human-readable names for the four corners, for the handle labels. */
const CORNER_NAMES: Record<ResizeCorner, () => string> = {
  nw: () => t('top left'),
  ne: () => t('top right'),
  sw: () => t('bottom left'),
  se: () => t('bottom right'),
};

const ResizeCorner = styled.button<{
  corner: ResizeCorner;
  depth: number;
}>`
  ${({ theme, corner, depth }) => {
    const west = corner === 'nw' || corner === 'sw';
    const north = corner === 'nw' || corner === 'ne';
    /*
     * On the frame at every depth. Where a container's corner is also its
     * child's, the two never compete: only the innermost hovered widget's
     * handles take presses, so the child's corner is the one reached from
     * inside it and the container's the one reached along its own edge.
     */
    // Out on the outline, which sits 2 units outside the box.
    const inset = -theme.sizeUnit * 2;
    return css`
      position: absolute;
      ${west ? 'left' : 'right'}: ${inset}px;
      ${north ? 'top' : 'bottom'}: ${inset}px;
      z-index: ${3 + depth};
      width: ${theme.sizeUnit * CORNER_UNITS}px;
      height: ${theme.sizeUnit * CORNER_UNITS}px;
      padding: 0;
      border: none;
      background: transparent;
      cursor: ${west === north ? 'nwse-resize' : 'nesw-resize'};
      touch-action: none;

      /* A two-line corner, the conventional resize affordance, laid on the
         corner of the widget's frame. */
      &::after {
        content: '';
        position: absolute;
        ${west ? 'left' : 'right'}: 0;
        ${north ? 'top' : 'bottom'}: 0;
        width: ${theme.sizeUnit * 3}px;
        height: ${theme.sizeUnit * 3}px;
        border-${west ? 'left' : 'right'}: 2px solid ${theme.colorIcon};
        border-${north ? 'top' : 'bottom'}: 2px solid ${theme.colorIcon};
        transition: border-color ${theme.motionDurationMid};
      }

      &:hover::after,
      &:focus-visible::after {
        border-color: ${theme.colorPrimary};
      }
    `;
  }}
`;

/**
 * A strip along one edge that resizes the widget along that axis: two units
 * either side of the widget's edge, between the corners.
 */
const ResizeEdgeZone = styled.button<{ edge: ResizeEdge; depth: number }>`
  ${({ theme, edge, depth }) => {
    const across = edge === 'e' || edge === 'w';
    const reach = theme.sizeUnit * 2;
    const clear = theme.sizeUnit * (CORNER_UNITS - 2);
    const side = { n: 'top', e: 'right', s: 'bottom', w: 'left' }[edge];
    return css`
      position: absolute;
      ${side}: -${reach}px;
      ${across ? 'top' : 'left'}: ${clear}px;
      ${across ? 'bottom' : 'right'}: ${clear}px;
      ${across ? 'width' : 'height'}: ${reach * 2}px;
      z-index: ${3 + depth};
      padding: 0;
      border: none;
      background: transparent;
      cursor: ${across ? 'ew-resize' : 'ns-resize'};
      touch-action: none;
    `;
  }}
`;

/** The grid's content width, kept current as the viewport changes. */
function useElementWidth(): [(element: HTMLDivElement | null) => void, number] {
  const [element, setElement] = useState<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(0);

  useEffect(() => {
    if (!element) return undefined;
    const measure = () => setWidth(element.clientWidth);
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [element]);

  return [setElement, width];
}

export interface CanvasGridSurfaceProps {
  childIds: string[];
  columns: number;
  gap: number;
  rowUnit: number;
  /**
   * Whether this grid stacks its children one under another, each across
   * every column, as a vertical filter bar does. A widget dropped into it
   * takes that shape; one dragged out takes its own natural size back.
   */
  stacked?: boolean;
  placements: Record<string, GridPlacement>;
  /**
   * Each child's stored layout. The preview resolves from these, as the
   * server does: an auto-placed child has no `col`/`row`, and resolving from
   * the rectangle it currently occupies would pin it there in the preview
   * while the server still places it freely.
   */
  layouts: Record<string, GridLayout>;
  constraints: Record<string, SpanConstraints>;
  /** Whether the user may drag and resize these widgets. */
  editable: boolean;
  /**
   * How deeply this grid is nested. A container's box begins where its first
   * child's does and its handles paint last, so without an offset per level a
   * container's grip would sit over its child's and swallow the click.
   */
  depth: number;
  /**
   * Whether the container around this grid draws chrome of its own above it,
   * such as a title; see `stepsAside`.
   */
  chromeAbove?: boolean;
  /**
   * Rows this grid's own container keeps above it for its chrome, as the
   * server reserves them. Nought for the root, which has no container.
   */
  chromeRows?: number;
  /** The container this grid lays out; the root grid's own id for the root. */
  parentId: string;
  /** Whether a child holds a grid of its own, and so is bounded, not scrolled. */
  isContainer?: (nodeId: string) => boolean;
  /** Whether a child sits on a padded card, whose title row the handles join. */
  isCard?: (nodeId: string) => boolean;
  /** Whether a child shows its change tag in its own title row. */
  titlesOwnMark?: (nodeId: string) => boolean;
  /** What to call a widget out loud, for the selection's accessible name. */
  labelOf?: (nodeId: string) => string;
  /** Each changed widget's change in the draft, for its mark. */
  marks?: Record<string, DraftChange['kind']>;
  onPlace: (
    nodeId: string,
    placement: GridPlacement,
    gesture?: LayoutGesture,
  ) => void;
  /**
   * Persist two widgets exchanging places, which is what a drop landing
   * squarely on one widget does.
   */
  onSwap: (
    nodeId: string,
    placement: GridPlacement,
    partnerId: string,
    partnerPlacement: GridPlacement,
    gesture?: LayoutGesture,
  ) => void;
  /**
   * Persist a widget dragged into this grid from another one. `index` is
   * where it belongs in this grid's reading order.
   */
  /** Takes a widget off the canvas. */
  onRemove: (nodeId: string) => void;
  onMove: (
    nodeId: string,
    parent: string,
    index: number,
    placement: GridPlacement,
    gesture?: LayoutGesture,
  ) => void;
  renderNode: (nodeId: string) => ReactNode;
}

export default function CanvasGridSurface({
  childIds,
  columns,
  gap,
  rowUnit,
  placements,
  layouts,
  constraints,
  editable,
  depth,
  chromeAbove = false,
  chromeRows = 0,
  parentId,
  isContainer = () => false,
  stacked = false,
  isCard = () => false,
  titlesOwnMark = () => false,
  labelOf = nodeId => nodeId,
  onPlace,
  onSwap,
  onMove,
  onRemove,
  renderNode,
  marks,
}: CanvasGridSurfaceProps) {
  const theme = useTheme();
  const drag = useCanvasDrag();
  const selection = useCanvasSelection();
  const [measureGrid, width] = useElementWidth();
  // Registered so a gesture anywhere on the canvas can find this grid under
  // the pointer, and so this one can find the others.
  const [gridNode, setGridNode] = useState<HTMLDivElement | null>(null);
  // Read by another grid's drag, so it has to be current without this grid
  // re-registering on every render.
  const contents = useRef({ childIds, layouts });
  contents.current = { childIds, layouts };
  const snapshot = useCallback(() => contents.current, []);
  useEffect(() => {
    if (!gridNode) return undefined;
    const node = gridNode.closest<HTMLElement>('[data-test="canvas-node"]');
    // A tab has no grid item: its box is its pane, not the whole Tabs widget,
    // and a hidden pane measures as nothing so drops land in the visible one.
    const pane = gridNode.closest<HTMLElement>('[role="tabpanel"]');
    return drag.register({
      parentId,
      element: gridNode,
      // The container this grid fills, whose box is the whole of what counts
      // as "inside" it. The root grid has no container and is its own.
      bounds: (pane && node?.contains(pane) ? pane : node) ?? gridNode,
      columns,
      gap,
      rowUnit,
      stacked,
      depth,
      snapshot,
    });
  }, [
    drag,
    gridNode,
    parentId,
    columns,
    gap,
    rowUnit,
    stacked,
    depth,
    snapshot,
  ]);

  // The grid node, for reading where it sits in the viewport mid-gesture.
  const grid = useRef<HTMLDivElement | null>(null);
  const gridRef = useCallback(
    (node: HTMLDivElement | null) => {
      grid.current = node;
      setGridNode(node);
      measureGrid(node);
    },
    [measureGrid],
  );

  /**
   * Where the dragged widget would land in another grid, when the pointer is
   * over one.
   *
   * A drag only sends `place` while the widget stays put, so without this a
   * widget cannot leave its container -- dropping a tile below its group just
   * grows the group. The destination is whichever grid is under the pointer,
   * and the landing is computed in *its* units: the origin the gesture
   * started from means nothing there.
   */
  const landingFor = useCallback(
    (current: Gesture, clientX: number, clientY: number) => {
      if (current.kind !== 'move') return undefined;
      // Not into itself: a container dragged across its own footprint is
      // still over its own grid, and asking the server to make it its own
      // child is refused -- taking an otherwise valid reposition with it.
      const hit = drag.gridAt(clientX, clientY, current.nodeId);
      const over = hit?.grid;
      if (!hit || !over || over.parentId === parentId) return undefined;
      const metrics: GridMetrics = {
        columns: over.columns,
        gap: over.gap,
        rowUnit: over.rowUnit,
      };
      // Placed against the same box it was found by, so detection and the
      // drop cannot disagree about where the grid is.
      const placement = crossGridSpans(
        placementAt(
          clientX,
          clientY,
          current.grabX,
          current.grabY,
          { left: hit.left, top: hit.top, width: hit.width },
          metrics,
          current.origin,
          columns,
        ),
        { stacked, gap, rowUnit, rowSpan: current.origin.rowSpan },
        { stacked: Boolean(over.stacked), ...metrics },
        constraints[current.nodeId],
      );
      // Its place in the destination's reading order, by the rule the server
      // applies on the drop.
      const there = over.snapshot();
      const resolved = resolveGrid(
        there.childIds.map(id => there.layouts[id] ?? {}),
        over.columns,
      );
      return {
        nodeId: current.nodeId,
        parentId: over.parentId,
        placement,
        index: insertIndex(resolved, placement),
      };
    },
    [columns, drag, parentId, stacked, gap, rowUnit, constraints],
  );

  /**
   * Where the grid sits in the viewport. Falls back to the gesture's own
   * origin when the node has gone, so a vanished grid reports no scrolling
   * rather than a jump to zero.
   */
  const originOf = useCallback((gesture: Gesture) => {
    const box = grid.current?.getBoundingClientRect();
    return box
      ? { left: box.left, top: box.top }
      : { left: gesture.startLeft, top: gesture.startTop };
  }, []);
  const [gesture, setGesture] = useState<Gesture>();

  // The neighbours slide between cells rather than jumping, and a dropped
  // widget slides home from the hand.
  const carried =
    gesture?.armed && gesture.kind === 'move' ? gesture.nodeId : undefined;
  useFlip(
    grid,
    drag.dragging || Boolean(gesture?.armed),
    carried,
    gesture ? { x: gesture.dx, y: gesture.dy } : undefined,
    ['translate', 'scale', 'box-shadow', 'opacity']
      .map(
        property =>
          `${property} ${theme.motionDurationMid} ${theme.motionEaseOut}`,
      )
      .join(', '),
  );

  // The page shows the gesture's pointer for as long as it runs. The pointer
  // is captured, so it may be over anything at all; left to the element
  // under it, it would flicker between the hand and whatever is passing by.
  const armedKind = gesture?.armed ? gesture.kind : undefined;
  const armedCorner = gesture?.corner;
  const astray = Boolean(gesture?.armed && gesture.astray);
  useEffect(() => {
    if (!armedKind) return undefined;
    const root = document.documentElement;
    const previous = root.style.cursor;
    if (astray) {
      // Off the canvas: letting go here drops nothing.
      root.style.cursor = 'not-allowed';
    } else {
      root.style.cursor =
        armedKind === 'move' ? 'grabbing' : RESIZE_CURSORS[armedCorner ?? 'se'];
    }
    return () => {
      root.style.cursor = previous;
    };
  }, [armedKind, armedCorner, astray]);

  /*
   * The widgets themselves, rendered once per set of children. A gesture
   * re-renders this grid on every pointer move, but only where the widgets
   * sit changes; handing React the same elements lets it skip every chart and
   * table inside them, which is most of the work.
   */
  const rendered = useMemo(
    () => new Map(childIds.map(childId => [childId, renderNode(childId)])),
    [childIds, renderNode],
  );
  // The handlers read the gesture directly, so committing never runs as a
  // side effect inside a state updater.
  const live = useRef<Gesture>();

  const update = useCallback((next: Gesture | undefined) => {
    live.current = next;
    setGesture(next);
  }, []);

  /** Where `from` would land given a pointer delta, in whole grid units. */
  const targetOf = useCallback(
    (
      nodeId: string,
      kind: GestureKind,
      from: GridPlacement,
      dx: number,
      dy: number,
      corner: ResizeHandle = 'se',
    ) => {
      const metrics: GridMetrics = { columns, gap, rowUnit };
      const delta = width > 0 ? gridDelta(dx, dy, width, metrics) : NO_DELTA;
      return kind === 'move'
        ? movedPlacement(from, delta, columns)
        : resizedPlacement(from, delta, columns, constraints[nodeId], corner);
    },
    [width, columns, gap, rowUnit, constraints],
  );

  /**
   * Where the widget is actually being held: `from` plus the pointer delta in
   * grid units, unrounded.
   *
   * `targetOf` rounds, because a layout is whole cells. This does not, so
   * `chooseDrop` can tell two readings of the drop apart by how near each
   * leaves the widget to the hand -- a decision the rounding would have made
   * first, and worse.
   */
  const aimAt = useCallback(
    (from: GridPlacement, dx: number, dy: number): Aim => {
      const metrics: GridMetrics = { columns, gap, rowUnit };
      const exact = exactDelta(dx, dy, width, metrics);
      const pitch = gridPitch(width, metrics);
      return {
        col: from.col + exact.cols,
        row: from.row + exact.rows,
        colPitch: pitch.col,
        rowPitch: pitch.row,
      };
    },
    [width, columns, gap, rowUnit],
  );

  /**
   * The reading the drop had a moment ago, for `select` to be sticky about.
   *
   * A ref, and written after the render that chose it: it is an input to the
   * next choice rather than something to re-render for, and putting it in
   * state would make every pointer move render twice to reach the same
   * answer. Cleared whenever no gesture is armed, so a new drag starts with
   * no history -- the previous one's reading has nothing to say about it.
   */
  const heldDrop = useRef<string>();

  /** The grid as the drop rules need to see it. */
  const gridState: GridState = useMemo(
    () => ({ childIds, layouts, placements, columns, constraints }),
    [childIds, layouts, placements, columns, constraints],
  );

  /**
   * Persists the drop of `nodeId` aimed at `aim` and snapped to `snap`, where
   * `origin` is the placement the gesture resolved against.
   *
   * What the drop *means* is not decided here: `chooseDrop` decides it, and
   * the preview asks it the same question with the same inputs, which is what
   * keeps the two from disagreeing. All that is left is sending the reading it
   * returned.
   */
  const commit = useCallback(
    (
      nodeId: string,
      kind: GestureKind,
      origin: GridPlacement,
      snap: GridPlacement | undefined,
      aim: Aim,
      held?: string,
      // Last on purpose: `held` is positional at the release call site, and
      // slipping a parameter in ahead of it silently binds the held candidate
      // to the wrong name -- which is the preview/commit disagreement the
      // comment below exists to rule out.
      //
      // A keyboard nudge reaches this through the same path as a drop, so
      // without it the nudge would be reported as a drag.
      via: 'pointer' | 'keyboard' = 'pointer',
    ) => {
      const placement = placements[nodeId];
      if (!snap || !placement) return;
      // `held` as well, so the release honours the stickiness the preview was
      // showing. Without it a drop sitting inside the sticky band would write
      // the cell the pointer is nearest rather than the one on screen -- the
      // one disagreement this whole arrangement exists to rule out.
      const chosen = chooseDrop(gridState, nodeId, kind, snap, aim, held);
      // Both no-op checks inside `changesAnything` matter. A gesture that
      // moved nothing resolves back to `origin`, and sending that would write
      // the geometry the widget had when it was grabbed over anything that
      // landed while the button was held -- a plain click on a handle would
      // revert a draft poll or another editor's resize. Comparing with the
      // current placement then drops a gesture that happens to land exactly
      // where the widget already sits.
      if (!chosen || !changesAnything(chosen, origin, placement)) return;
      const { drop } = chosen;
      // The surface calls a pointer drag a "move"; the event says "drag", so
      // it cannot be confused with the `move` operation.
      const gesture: LayoutGesture =
        via === 'keyboard' ? 'keyboard' : kind === 'resize' ? 'resize' : 'drag';
      if (drop.kind === 'swap' && drop.partner) {
        // Both halves of the exchange, where the grid settled them -- so the
        // drop holds still instead of jumping while the write is in flight.
        onSwap(
          nodeId,
          chosen.placements[nodeId],
          drop.partner,
          chosen.placements[drop.partner],
          gesture,
        );
        return;
      }
      onPlace(nodeId, drop.target, gesture);
    },
    [onPlace, onSwap, placements, gridState],
  );

  const begin =
    (
      nodeId: string,
      kind: GestureKind,
      armed = true,
      corner: ResizeHandle = 'se',
    ) =>
    (event: ReactPointerEvent<HTMLElement>) => {
      if (event.button !== 0) return;
      // React routes events from a portalled child through this handler even
      // though it renders outside this subtree, so a press inside a modal the
      // widget opened arrives here looking like a press on the widget. The
      // DOM knows better than the React tree does.
      if (
        !(event.target instanceof Node) ||
        !event.currentTarget.contains(event.target)
      ) {
        return;
      }
      // Only a deferred press is checked. A handle press is unambiguous, and
      // a handle is itself a button, so checking it would reject every one.
      if (!armed && ownedBy(event, OWN_GESTURE)) return;
      // One gesture at a time. A second finger on another handle also reports
      // button 0, and letting it replace the live gesture would strand the
      // first pointer: its move and up events fail the pointerId guards, so
      // its drag would be dropped without ever being committed.
      if (live.current) return;
      const origin = placements[nodeId];
      if (!origin) return;
      // A deferred press does not stop propagation -- a click has to reach
      // the widget -- so it bubbles to this grid and to every grid containing
      // it, and each would start its own gesture. The innermost runs first
      // and claims the press; the rest stand down.
      if (claimedPresses.has(event.nativeEvent)) return;
      claimedPresses.add(event.nativeEvent);
      // Pin where every grid is, before any preview starts moving them: a
      // container has to stay where the user is aiming rather than being
      // pushed along with the rest of its grid. At the press, because that is
      // the last moment the targets are where the user aimed.
      drag.freeze();
      // A handle press is a drag from the start; a press on the body is a
      // click until it travels, and says so at the threshold instead.
      if (armed) drag.arm();
      // Where the grid sits now, so later moves can tell scrolling apart from
      // pointer travel.
      const box = grid.current?.getBoundingClientRect();
      if (armed) {
        event.preventDefault();
        event.stopPropagation();
        // A handle owns the pointer from the first move. A deferred press
        // must not, or the release and the click after it would be
        // retargeted here from whatever was actually pressed.
        event.currentTarget.setPointerCapture(event.pointerId);
      }
      update({
        nodeId,
        kind,
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        startLeft: box?.left ?? 0,
        startTop: box?.top ?? 0,
        // Measured against where the widget sits in this grid, which is the
        // only place its origin means anything.
        grabX:
          event.clientX -
          ((box?.left ?? 0) +
            (origin.col - 1) * gridPitch(width, { columns, gap, rowUnit }).col),
        grabY:
          event.clientY -
          ((box?.top ?? 0) + (origin.row - 1) * (rowUnit + gap)),
        dx: 0,
        dy: 0,
        lastX: event.clientX,
        lastY: event.clientY,
        origin,
        armed,
        capture: event.currentTarget,
        corner,
        heldHeight: grid.current?.offsetHeight ?? 0,
        astray: false,
      });
    };

  /**
   * A live gesture is moved and released from the window, not from the widget
   * it started on.
   *
   * An unarmed body press holds no pointer capture -- it has to let a click
   * through to the widget -- so its events go wherever the pointer is: over a
   * neighbour, outside the grid, or onto a child that stops them. None of
   * those reach the widget that was pressed, so it would never see the
   * release, and since only one gesture may be live at a time the grid would
   * then refuse every later drag and resize. The window sees every pointer
   * event, captured or not, which makes it the one place a gesture can always
   * be released from. It is also how a fast drag arms at all: the first move
   * after the press can already be well outside the widget.
   */
  const gestureLive = gesture !== undefined;
  useEffect(() => {
    if (!gestureLive) return undefined;

    const onPointerMove = (event: PointerEvent) => {
      const { current } = live;
      if (!current || current.pointerId !== event.pointerId) return;
      const at = originOf(current);
      const moved = travelled(
        current,
        event.clientX,
        event.clientY,
        at.left,
        at.top,
      );
      /*
       * A deferred gesture arms only once the *pointer* has really travelled.
       *
       * Measured from where the press landed, not from `moved`, which folds
       * in how far the content has scrolled since. Holding a widget and
       * wheel-scrolling a few rows without moving the hand would otherwise
       * put the threshold behind you, so the next pixel of pointer movement
       * arms a drag the user never began -- and releasing writes it.
       */
      const armed =
        current.armed ||
        Math.hypot(
          event.clientX - current.startX,
          event.clientY - current.startY,
        ) >= DRAG_THRESHOLD;
      if (!armed) return;
      if (!current.armed) {
        // It is a drag after all. The canvas is told here rather than at the
        // press, so a plain click does not flash every widget's edges.
        drag.arm();
        if (current.capture.isConnected) {
          // Take the pointer from here on. Capturing on the press instead
          // would retarget the release and the click after it, and the
          // widget's own controls would never fire.
          current.capture.setPointerCapture(current.pointerId);
        }
      }
      // Only a move can stray: a resize is anchored to the widget's far
      // corner and stays on the canvas however far the hand goes.
      const strayed =
        current.kind === 'move' &&
        !drag.insideCanvas(event.clientX, event.clientY);
      update({
        ...current,
        ...moved,
        lastX: event.clientX,
        lastY: event.clientY,
        armed,
        astray: strayed,
      });
      // Over another grid? Then that grid shows the drop, and this one
      // reflows as though the widget had already left.
      drag.setLanding(
        strayed ? undefined : landingFor(current, event.clientX, event.clientY),
      );
    };

    /**
     * Scrolling moves the content under a still pointer, so the widget has
     * travelled even though no pointer event fires. The release folds that in,
     * so without this the drop would land somewhere the preview never showed.
     *
     * Only an armed gesture follows it: a press held while the user scrolls is
     * not a drag, and arming on scroll alone would move a widget the user only
     * meant to scroll past.
     */
    const onScroll = () => {
      const { current } = live;
      if (!current || !current.armed) return;
      const at = originOf(current);
      // What is under the pointer changes too, so the rest of what a move
      // works out is worked out again, or the release would disagree with it.
      const strayed =
        current.kind === 'move' &&
        !drag.insideCanvas(current.lastX, current.lastY);
      update({
        ...current,
        ...travelled(current, current.lastX, current.lastY, at.left, at.top),
        astray: strayed,
      });
      drag.setLanding(
        strayed ? undefined : landingFor(current, current.lastX, current.lastY),
      );
    };

    const onUp = (event: PointerEvent) => {
      const { current } = live;
      if (!current || current.pointerId !== event.pointerId) return;
      update(undefined);
      // Let go off the canvas: nothing to drop on, so nothing is written.
      // Judged from the release's own position, as the landing is below.
      const strayed =
        current.armed &&
        current.kind === 'move' &&
        !drag.insideCanvas(event.clientX, event.clientY);
      // Where it landed, from the release event's own position: the pointer
      // can travel between the last move and the release, and the drop
      // belongs where the user let go.
      const landed =
        current.armed && !strayed
          ? landingFor(current, event.clientX, event.clientY)
          : undefined;
      drag.setLanding(undefined);
      drag.release();
      if (!current.armed || strayed) return;
      if (landed) {
        // It left its container, which the server takes as a different
        // operation: the layout alone cannot say where a widget now lives.
        onMove(
          landed.nodeId,
          landed.parentId,
          landed.index,
          landed.placement,
          'drag',
        );
        return;
      }
      const at = originOf(current);
      const { dx, dy } = travelled(
        current,
        event.clientX,
        event.clientY,
        at.left,
        at.top,
      );
      commit(
        current.nodeId,
        current.kind,
        current.origin,
        targetOf(
          current.nodeId,
          current.kind,
          current.origin,
          dx,
          dy,
          current.corner,
        ),
        aimAt(current.origin, dx, dy),
        heldDrop.current,
      );
    };

    // Only the pointer that owns the gesture may cancel it, so a second
    // pointer going away elsewhere doesn't discard this one.
    const abandon = () => {
      const { current } = live;
      if (!current) return;
      update(undefined);
      drag.setLanding(undefined);
      drag.release();
    };

    const onCancel = (event: PointerEvent) => {
      const { current } = live;
      if (!current || current.pointerId !== event.pointerId) return;
      abandon();
    };

    /**
     * Escape abandons the gesture: the widget goes back where it was and the
     * release that follows writes nothing, since by then nothing is live. The
     * pointer is let go of as well, so the handle does not keep swallowing
     * the pointer's events until the button comes up.
     */
    const onKeyDown = (event: KeyboardEvent) => {
      const { current } = live;
      if (!current || event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      if (current.capture.hasPointerCapture?.(current.pointerId)) {
        current.capture.releasePointerCapture(current.pointerId);
      }
      abandon();
    };

    // Capture phase, so these run before anything in the document: a widget
    // that stops `pointerup` for its own reasons would otherwise keep the
    // release from ever reaching here.
    window.addEventListener('pointermove', onPointerMove, true);
    window.addEventListener('pointerup', onUp, true);
    window.addEventListener('pointercancel', onCancel, true);
    window.addEventListener('keydown', onKeyDown, true);
    // Capture phase for `scroll` as well, which does not bubble: a listener
    // here still sees a scroll on any element on its way down.
    window.addEventListener('scroll', onScroll, true);

    /*
     * Holding a widget near the top or bottom of the view scrolls it, faster
     * the nearer the edge, so a widget can be carried further than the
     * screen shows without letting go. The scroll itself is folded into the
     * gesture by `onScroll`, as any scroll is.
     *
     * Only once the pointer has been clear of the edges: a widget grabbed in
     * the lower part of a short window would otherwise scroll away under the
     * hand before it could be dropped between its neighbours there. Carried
     * off the canvas, it scrolls nothing: there is nowhere there to drop it.
     */
    const scroller = grid.current ? scrollerOf(grid.current) : window;
    let frame = 0;
    let clearOfEdges = false;
    const tick = () => {
      frame = requestAnimationFrame(tick);
      const { current } = live;
      if (!current || !current.armed || current.astray) return;
      const box =
        scroller instanceof Window
          ? { top: 0, bottom: window.innerHeight }
          : scroller.getBoundingClientRect();
      const step = autoScrollStep(
        current.lastY,
        box.top,
        box.bottom,
        AUTO_SCROLL_MARGIN,
        AUTO_SCROLL_MAX,
      );
      if (step === 0) {
        clearOfEdges = true;
      } else if (clearOfEdges) {
        scroller.scrollBy(0, step);
      }
    };
    if (typeof requestAnimationFrame === 'function') {
      frame = requestAnimationFrame(tick);
    }

    return () => {
      window.removeEventListener('pointermove', onPointerMove, true);
      window.removeEventListener('pointerup', onUp, true);
      window.removeEventListener('pointercancel', onCancel, true);
      window.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('scroll', onScroll, true);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [gestureLive, commit, targetOf, aimAt, update, drag, landingFor, onMove]);

  // A gesture whose node stops being placeable, or that editing has stopped
  // allowing, can never be released by its own handle: that handle is gone,
  // so its up and cancel events never fire. Without this the gesture would
  // persist, leaving the drop preview on screen and -- because only one
  // gesture may be live at a time -- blocking every later drag and resize.
  const { setLanding, release } = drag;
  useEffect(() => {
    const { current } = live;
    if (!current) return;
    // `childIds` as well as `placements`: placements are canvas-wide, so a
    // node moved into another container is still placed, just not here -- and
    // its handle has unmounted, so it can never release the gesture itself.
    if (
      !editable ||
      !placements[current.nodeId] ||
      !childIds.includes(current.nodeId)
    ) {
      update(undefined);
      setLanding(undefined);
      release();
    }
  }, [editable, placements, childIds, update, setLanding, release]);

  /**
   * One cell of movement or resizing, as a key press asks for it.
   *
   * The same clamping a drag goes through, so a nudge can no more produce a
   * layout the server rejects than a drop can. Shared by the handles and by
   * the selection, which both offer the arrow keys.
   */
  const nudge = useCallback(
    (
      nodeId: string,
      kind: GestureKind,
      corner: ResizeHandle,
      delta: GridDelta,
    ) => {
      const placement = placements[nodeId];
      if (!placement) return;
      const target =
        kind === 'move'
          ? movedPlacement(placement, delta, columns)
          : resizedPlacement(
              placement,
              delta,
              columns,
              constraints[nodeId],
              corner,
            );
      // A key press aims at exactly one cell, so that cell *is* the aim:
      // there is no fraction for the readings to be told apart by, and a
      // nudge onto a neighbour's own slot trades places with it just as a
      // drop there does.
      commit(
        nodeId,
        kind,
        placement,
        target,
        aimAt(target, 0, 0),
        undefined,
        'keyboard',
      );
    },
    [placements, commit, columns, constraints, aimAt],
  );

  /**
   * Clicking a widget selects it.
   *
   * The innermost one: a click inside a group is about the widget it landed
   * on, and the group is selected by clicking its own space instead. A press
   * a control owns selects nothing -- pressing a filter's dropdown is about
   * the filter, not about the widget holding it.
   */
  const selectOnClick =
    (nodeId: string) => (event: ReactMouseEvent<HTMLElement>) => {
      // A widget's modal renders in a portal outside this subtree, and React
      // routes its clicks through here: without this, clicking inside "View
      // query" selects the widget behind it.
      if (
        !(event.target instanceof Node) ||
        !event.currentTarget.contains(event.target)
      ) {
        return;
      }
      if (ownedBy(event, OWN_CLICK)) return;
      event.stopPropagation();
      selection.select(nodeId);
    };

  /**
   * The keyboard on the widget itself: Enter or Space selects, Escape lets
   * go, and once it is selected the arrows move it -- with Shift, resize it.
   *
   * Which means the layout is reachable without first finding a handle that
   * is only 16px across and only appears on hover.
   */
  const keysOnWidget =
    (nodeId: string, selected: boolean) =>
    (event: ReactKeyboardEvent<HTMLElement>) => {
      // Only keys pressed on the widget itself. The handles answer the arrows
      // too and do not stop them bubbling, so without this one press would
      // commit twice; and a widget's own field or dropdown must keep its
      // arrows.
      if (event.target !== event.currentTarget) return;
      // Leaves every shortcut to whoever owns it -- Cmd/Ctrl+Z to the toolbar.
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        selection.select(nodeId);
        return;
      }
      if (event.key === 'Escape') {
        // Focus stays where it is, so Tab carries on from here.
        event.preventDefault();
        selection.select(undefined);
        return;
      }
      const step = ARROW_STEPS[event.key];
      // Selected, not merely focused: tabbing through a canvas would
      // otherwise rearrange it on the way past.
      if (!step || !selected) return;
      // A nudge resolves against the stored placement while a live gesture
      // resolves against the one it was grabbed at; interleaving them would
      // persist a rectangle nobody saw.
      if (live.current) return;
      // Or the page scrolls under the widget instead.
      event.preventDefault();
      nudge(nodeId, event.shiftKey ? 'resize' : 'move', 'se', step);
    };

  /**
   * Arrow keys do what dragging that handle does, one cell at a time, so the
   * layout is reachable without a pointer: the grip moves the widget, the
   * resize corner resizes it.
   */
  const onKeyDown =
    (nodeId: string, kind: GestureKind, corner: ResizeHandle = 'se') =>
    (event: ReactKeyboardEvent<HTMLButtonElement>) => {
      const step = ARROW_STEPS[event.key];
      if (!step) return;
      event.preventDefault();
      nudge(nodeId, kind, corner, step);
    };

  // Nothing is previewed off the canvas: the neighbours go back to their
  // places, which is also what a release there leaves.
  const preview =
    gesture?.armed && !gesture.astray
      ? targetOf(
          gesture.nodeId,
          gesture.kind,
          gesture.origin,
          gesture.dx,
          gesture.dy,
          gesture.corner,
        )
      : undefined;
  // A drag that has wandered into another grid. The one it came from shows
  // the widget gone; the one under the pointer shows it arriving.
  const { landing } = drag;
  const leaving = Boolean(gesture?.armed && landing?.nodeId === gesture.nodeId);
  const arriving = landing?.parentId === parentId ? landing : undefined;

  // What the drop would mean as things stand, settled. The release asks
  // `chooseDrop` the same question from the same inputs, so the widgets shown
  // moving aside under the pointer are the ones the write moves: the preview
  // is the write's own answer rather than a second opinion about it.
  const choice =
    gesture?.armed && preview
      ? chooseDrop(
          gridState,
          gesture.nodeId,
          gesture.kind,
          preview,
          aimAt(gesture.origin, gesture.dx, gesture.dy),
          heldDrop.current,
        )
      : undefined;
  const chosen = gesture?.armed ? choice?.drop.id : undefined;
  useEffect(() => {
    heldDrop.current = chosen;
  }, [chosen]);

  // Where every widget sits for the layout being previewed. Runs the same
  // rules the server will apply on the drop, so the neighbours move aside
  // under the pointer and nothing jumps once the write lands.
  const shown = (() => {
    if (arriving) {
      // Settled with the incoming widget in place, so this grid's children
      // make room for it before the drop rather than after. Replayed as the
      // server's `move` is: with no layout of its own here, it grows to the
      // height of the row it lands on, within its limits.
      return previewGrid(
        childIds,
        layouts,
        placements,
        arriving.nodeId,
        arriving.placement,
        columns,
        constraints,
      );
    }
    if (leaving) {
      // Resolved without it: it belongs to another grid now.
      const without = childIds.filter(id => id !== gesture?.nodeId);
      const resolved = resolveGrid(
        without.map(id => layouts[id] ?? {}),
        columns,
      );
      return Object.fromEntries(
        without.map((id, index) => [id, resolved[index]]),
      );
    }
    if (choice) return choice.placements;
    // No gesture of this grid's own -- one runs at a time, so a gesture
    // inside one of these containers is not this grid's. That container can
    // still have come to need more room than it is stored as holding.
    return (
      withRoom(childIds, layouts, placements, columns, drag.extents) ??
      placements
    );
  })();

  // Where the dragged widget is headed: the drop for a move, its new size for
  // a resize. Nothing while it is over another grid.
  const aimed =
    gesture?.armed && !leaving
      ? gesture.kind === 'move'
        ? choice?.rect
        : shown[gesture.nodeId]
      : undefined;
  const guides = aimed
    ? alignmentGuides(
        aimed,
        childIds
          .filter(id => id !== gesture?.nodeId && shown[id])
          .map(id => shown[id]),
      )
    : [];

  /*
   * How tall this grid's container has to be to hold what the gesture has
   * done to it, while the gesture is still running.
   *
   * The container is grown to fit on the write (`_fit`), and the client
   * mirrors that from the stored layouts -- neither of which a live gesture
   * has reached. So resizing a widget inside a group pushed its siblings past
   * the group's bottom edge, and a container does not clip mid-gesture, so
   * they were drawn over whatever came after it until the drop put it right.
   *
   * Reported rather than applied here: the grid that draws this one's
   * container is a different grid, and only this one knows what it now needs.
   */
  //
  // The root grid is left out. Nothing reads its extent -- it is nobody's
  // child, so no grid ever looks it up -- and reporting one would put a
  // number into shared state on every move of every drag, re-rendering every
  // grid for an answer none of them wants. No test can see the difference,
  // which is why it is written down here.
  const needed =
    gesture?.armed && depth > 0
      ? Object.values(shown).reduce(
          (tallest, rect) => Math.max(tallest, rect.row + rect.rowSpan - 1),
          0,
        )
      : 0;
  const { setExtent } = drag;
  useEffect(() => {
    if (needed === 0) return undefined;
    setExtent(parentId, needed + chromeRows);
    return () => setExtent(parentId, undefined);
  }, [setExtent, parentId, needed, chromeRows]);

  return (
    <Grid
      ref={gridRef}
      columns={columns}
      gap={gap}
      rowUnit={rowUnit}
      heldHeight={gesture?.heldHeight}
      $fill={depth > 0}
      // The root grid's own space is the canvas's background: a click that
      // reaches it is a click on nothing, and lets the selection go. Only the
      // root -- a click on a container's empty space is a click on that
      // container, and selects it.
      {...(depth === 0 && editable
        ? {
            onClick: (event: ReactMouseEvent<HTMLElement>) => {
              if (event.target === event.currentTarget) selection.select();
            },
          }
        : {})}
      data-test="canvas-grid-surface"
    >
      {/* Nothing here yet, and nowhere to aim: say where the space is. */}
      {editable && childIds.length === 0 && (
        <EmptyDrop $active={drag.dragging} data-test="canvas-empty-drop">
          {t('Drop a widget here')}
        </EmptyDrop>
      )}
      {/* The widget is arriving from another grid: show where it lands. */}
      {arriving && (
        <DropPreview
          placement={shown[arriving.nodeId] ?? arriving.placement}
          data-flip-id="drop"
          data-test="canvas-drop-preview"
        />
      )}
      {/* Its own drag, as long as it has not wandered off to another grid. */}
      {!leaving &&
        choice &&
        gesture &&
        gesture.kind === 'move' &&
        !samePlacement(choice.drop.target, gesture.origin) && (
          <DropPreview
            // The chosen reading throughout -- whether to draw the outline as
            // well as where. Asked of the cell the pointer rounds to instead,
            // a hand resting on a boundary blinked it in and out: the
            // rounding flips either side of the line while the reading
            // stickiness holds does not.
            placement={choice.rect}
            data-flip-id="drop"
            data-test="canvas-drop-preview"
          />
        )}
      {guides.map(guide => (
        <Guide
          key={`${guide.axis}${guide.edge}${guide.line}`}
          guide={guide}
          data-test="canvas-snap-guide"
        />
      ))}
      {childIds.map(childId => {
        const dragging = gesture?.armed && gesture.nodeId === childId;
        // Neighbours follow the previewed layout, so they move aside while
        // the pointer is still down.
        //
        // A widget being *moved* stays in the cells it was grabbed from,
        // because the pointer offset below is what carries it; placing it
        // where it would land as well would move it twice. One being
        // *resized* has no such offset, so it takes the previewed size
        // directly and grows and shrinks under the hand -- which is the
        // thing a resize is asking to see.
        const inHand = dragging && gesture?.kind === 'move';
        const placed = inHand ? placements[childId] : shown[childId];
        // The handles stay in one row along the top. A child whose top-right
        // corner is its container's moves its cluster left of the container's
        // rather than sharing the spot.
        // On a card the row is the card's title row, inside its padding.
        const handlesTop = isCard(childId)
          ? theme.sizeUnit * (CARD_PADDING_UNITS - 1)
          : 0;
        const handleShift = stepsAside(depth, placed, columns, chromeAbove)
          ? theme.sizeUnit * HANDLE_STEP_UNITS * depth
          : 0;
        const selectable = editable && Boolean(placements[childId]);
        const selected = selection.selectedId === childId;
        const mark = marks?.[childId];
        // The container this drag would land in. Its own box, not the grid
        // inside it: the box is what the drop is tested against, and a
        // group's grid is that box less the title above it.
        const destination = landing?.parentId === childId;
        return (
          <GridItem
            key={childId}
            placement={inHand && gesture ? gesture.origin : placed}
            dragging={inHand}
            data-dragging={inHand ? 'true' : undefined}
            offset={inHand ? { x: gesture.dx, y: gesture.dy } : undefined}
            data-flip-id={childId}
            data-test="canvas-node"
            data-node-id={childId}
          >
            <Interactive
              className="canvas-interactive"
              showBounds={drag.dragging}
              $editable={editable}
              $destination={destination}
              data-destination={destination ? 'true' : undefined}
              {...(selectable
                ? {
                    onPointerDown: begin(childId, 'move', false),
                    onClick: selectOnClick(childId),
                    // The press surface is a button so it can be selected and
                    // reached by keyboard; `data-canvas-selectable` keeps it
                    // out of the controls a press belongs to (see
                    // `OWN_GESTURE`), and the nested handles are the a11y
                    // price of that, as they are on any card whose whole face
                    // is clickable.
                    'data-canvas-selectable': true,
                    // eslint-disable-next-line jsx-a11y/prefer-tag-over-role
                    role: 'button',
                    tabIndex: 0,
                    'aria-pressed': selected,
                    'aria-label': labelOf(childId),
                    onKeyDown: keysOnWidget(childId, selected),
                  }
                : {})}
            >
              <WidgetBody
                editable={editable}
                offset={handlesTop}
                shift={handleShift}
                depth={depth}
                overflow={overflowFor(isContainer(childId), drag.dragging)}
              >
                {rendered.get(childId)}
              </WidgetBody>
              {mark && mark !== 'removed' && !titlesOwnMark(childId) && (
                <Mark depth={depth} shift={handleShift} rowTop={handlesTop}>
                  <ChangeTag kind={mark} data-test="canvas-widget-mark" />
                </Mark>
              )}
              {editable && placements[childId] && (
                <>
                  <Tooltip
                    title={t('Drag to move')}
                    placement="top"
                    mouseEnterDelay={0.4}
                  >
                    <Grip
                      type="button"
                      depth={depth}
                      shift={handleShift}
                      rowTop={handlesTop}
                      className="canvas-handle"
                      aria-label={t('Move widget')}
                      data-test="canvas-drag-handle"
                      onPointerDown={begin(childId, 'move')}
                      onKeyDown={onKeyDown(childId, 'move')}
                    >
                      <Icons.HolderOutlined iconSize="s" />
                    </Grip>
                  </Tooltip>
                  <Remove
                    type="button"
                    depth={depth}
                    shift={handleShift}
                    rowTop={handlesTop}
                    className="canvas-handle"
                    aria-label={t('Remove widget')}
                    data-test="canvas-remove-handle"
                    // A button, so `OWN_CLICK` already keeps this click from
                    // also selecting the widget being removed.
                    onClick={() => onRemove(childId)}
                  >
                    <Icons.DeleteOutlined iconSize="s" />
                  </Remove>
                  {RESIZE_EDGES.map(edge => (
                    // Pointer-only: the corners and Shift+arrows already
                    // resize from the keyboard.
                    <ResizeEdgeZone
                      key={edge}
                      type="button"
                      edge={edge}
                      depth={depth}
                      className="canvas-handle"
                      tabIndex={-1}
                      aria-hidden
                      data-test="canvas-resize-edge"
                      data-edge={edge}
                      onPointerDown={begin(childId, 'resize', true, edge)}
                    />
                  ))}
                  {RESIZE_CORNERS.map(corner => (
                    <ResizeCorner
                      key={corner}
                      type="button"
                      corner={corner}
                      depth={depth}
                      className="canvas-handle"
                      aria-label={t(
                        'Resize widget from the %s corner',
                        CORNER_NAMES[corner](),
                      )}
                      data-test="canvas-resize-handle"
                      data-corner={corner}
                      onPointerDown={begin(childId, 'resize', true, corner)}
                      onKeyDown={onKeyDown(childId, 'resize', corner)}
                    />
                  ))}
                </>
              )}
              {selected && (
                <Selected depth={depth} data-test="canvas-selected" />
              )}
              {dragging && gesture?.kind === 'resize' && placed && (
                <SizeBadge data-test="canvas-size-badge">
                  {`${placed.colSpan} × ${placed.rowSpan}`}
                </SizeBadge>
              )}
            </Interactive>
          </GridItem>
        );
      })}
    </Grid>
  );
}

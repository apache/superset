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
 * @fileoverview Derives a continuous, unpaginated print layout from a
 * `CanvasSnapshot` at one printable width. Pure: the snapshot is only read,
 * and the live provider is never touched. See `README.md` alongside for the
 * rules this implements and their known limitations.
 */

import { resolvePrintableArea } from './units';
import {
  PRINT_CONTRACT_VERSION,
  type CanvasSnapshot,
  type DashboardNode,
  type PrintHeight,
  type PrintItem,
  type PrintLayout,
  type PrintRow,
  type PrintSection,
  type PrintSettings,
} from './types';

interface PackedRect {
  x: number;
  y: number;
  w: number;
  h: number;
}
const DEFAULT_COLUMNS = 24;

/** Containers whose direct children are labelled sections (a pane, a slide). */
const SECTIONED_TYPES: ReadonlySet<string> = new Set(['tabs']);

const DEFAULT_GAP_PX = 16;
const DEFAULT_ROW_UNIT_PX = 32;
const DEFAULT_CONTAINER_INSET_PX = 16;

/**
 * The narrowest a block may be printed before it stops being readable, in
 * CSS px. A block whose proportional share of the page is narrower than
 * this is widened to it, and wraps onto a row of its own if it then no
 * longer fits beside its neighbours.
 */
export const MIN_READABLE_WIDTH_PX: Readonly<Record<string, number>> = {
  echarts: 320,
  'ag-grid-table': 480,
  markdown: 240,
  'metric-tile': 160,
  'filter.select': 200,
  'filter.time_range': 200,
};
/** Minimum width for a leaf type with no entry above (e.g. an extension's). */
export const FALLBACK_MIN_WIDTH_PX = 280;
/** Minimum width for any container. */
export const CONTAINER_MIN_WIDTH_PX = 320;

/** Leaf types that grow to fit what they render instead of filling a box. */
const CONTENT_HEIGHT_TYPES: ReadonlySet<string> = new Set([
  'markdown',
  'ag-grid-table',
  'filter.select',
  'filter.time_range',
  'balloons',
]);

/** The shortest a fixed-height block (a chart) is ever printed, in CSS px. */
export const MIN_FIXED_HEIGHT_PX = 120;

/**
 * Height for a fixed-height block in a flow container nobody has resized
 * (no `rowSpan`), where the canvas flexes it to fill the area instead.
 * Mirrors `DEFAULT_FLOW_ITEM_HEIGHT` in `flowContent.tsx`, restated so this
 * module stays free of React imports.
 */
export const DEFAULT_FLOW_HEIGHT_PX = 360;

/** A child together with where it sits in its parent's grid, if it has one. */
export interface OrderedChild {
  node: DashboardNode;
  /** Root-grid children only: the resolved 0-based placement. */
  rect?: PackedRect;
}

/** Resolved, per-call settings every layout step reads. */
export interface LayoutContext {
  snapshot: CanvasSnapshot;
  gapPx: number;
  rowUnitPx: number;
  insetPx: number;
  maxHeightPx: number;
  collapsed: 'expand' | 'omit';
}

const isContainer = (node: DashboardNode): boolean =>
  node.children !== undefined;

const clamp = (value: number, min: number, max: number): number =>
  Math.min(Math.max(value, min), max);

/**
 * The order a container's children are read in.
 *
 * In each grid, use the server-resolved rectangles, then read by
 * starting row, starting column, and
 * `children` index as a stable tie-breaker. Every other container is a
 * flow, whose `children` order already is its reading order.
 *
 * Ids that do not resolve in the snapshot are skipped.
 */
export function resolveReadingOrder(
  container: DashboardNode,
  snapshot: CanvasSnapshot,
): OrderedChild[] {
  const getNode = (id: string): DashboardNode | undefined => snapshot.nodes[id];
  const children = (container.children ?? []).flatMap(id => {
    const node = getNode(id);
    return node ? [node] : [];
  });

  if (
    container.id !== snapshot.rootId &&
    snapshot.gridColumns[container.id] === undefined
  ) {
    return children.map(node => ({ node }));
  }

  const packed = Object.fromEntries(
    children.map(node => {
      const placement = snapshot.placements[node.id];
      if (!placement) throw new Error(`[print] Missing placement: ${node.id}`);
      return [
        node.id,
        {
          x: placement.col - 1,
          y: placement.row - 1,
          w: placement.colSpan,
          h: placement.rowSpan,
        },
      ];
    }),
  );
  return children
    .map((node, index) => ({ node, index, rect: packed[node.id] }))
    .sort(
      (a, b) => a.rect.y - b.rect.y || a.rect.x - b.rect.x || a.index - b.index,
    )
    .map(({ node, rect }) => ({ node, rect }));
}

/** The readable minimum width for `node`, never wider than `availablePx`. */
export function minReadableWidth(
  node: DashboardNode,
  availablePx: number,
): number {
  const min =
    MIN_READABLE_WIDTH_PX[node.type] ??
    (isContainer(node) ? CONTAINER_MIN_WIDTH_PX : FALLBACK_MIN_WIDTH_PX);
  return Math.min(min, availablePx);
}

/**
 * The width a block asks for and the height it gets.
 *
 * Width: a root-grid block starts from its proportional share of the
 * printable width (`colSpan` of the grid's columns, net of gaps), raised
 * to its type's minimum readable width and capped at the available width.
 * A flow child takes the whole available width, as on the canvas.
 *
 * Height: text, tables and every container grow to fit their content.
 * Everything else keeps the height it was drawn at on the canvas, bounded
 * between `MIN_FIXED_HEIGHT_PX` and one printable page, so no single block
 * ever needs more than one page. On the root grid, `rowSpan` counts row
 * tracks (`rowUnit` tall, `gap` apart); in a flow it already is pixels.
 */
export function choosePrintDimensions(
  child: OrderedChild,
  columns: number,
  availableWidthPx: number,
  ctx: LayoutContext,
): { widthPx: number; height: PrintHeight } {
  const { node, rect } = child;

  let widthPx = availableWidthPx;
  if (rect) {
    const share =
      (rect.w / columns) * (availableWidthPx + ctx.gapPx) - ctx.gapPx;
    widthPx = clamp(
      share,
      minReadableWidth(node, availableWidthPx),
      availableWidthPx,
    );
  }

  if (isContainer(node) || CONTENT_HEIGHT_TYPES.has(node.type)) {
    return { widthPx: Math.floor(widthPx), height: { policy: 'content' } };
  }

  const sourcePx = rect
    ? rect.h * (ctx.rowUnitPx + ctx.gapPx) - ctx.gapPx
    : (node.layout?.rowSpan ?? DEFAULT_FLOW_HEIGHT_PX);
  return {
    widthPx: Math.floor(widthPx),
    height: {
      policy: 'fixed',
      px: Math.round(clamp(sourcePx, MIN_FIXED_HEIGHT_PX, ctx.maxHeightPx)),
    },
  };
}

/**
 * Groups root-grid children (in reading order) into bands: runs of blocks
 * whose row ranges overlap, directly or through a neighbour. A band is what
 * the canvas reads as one row, even when one block in it is taller than the
 * others. Blocks never move between bands, so nothing printed ends up above
 * something that was drawn above it.
 */
export function groupIntoBands(ordered: OrderedChild[]): OrderedChild[][] {
  const bands: OrderedChild[][] = [];
  let bandBottom = -1;
  ordered.forEach(child => {
    const rect = child.rect!;
    if (bands.length === 0 || rect.y >= bandBottom) {
      bands.push([child]);
      bandBottom = rect.y + rect.h;
    } else {
      bands[bands.length - 1].push(child);
      bandBottom = Math.max(bandBottom, rect.y + rect.h);
    }
  });
  return bands;
}

/**
 * Packs blocks into rows greedily, in order: a block joins the current row
 * only if its width plus one gap still fits; otherwise it starts the next.
 *
 * When the blocks fit in a single row they keep their chosen widths, so a
 * band the author left partly empty stays partly empty. When they had to
 * wrap, each resulting row is stretched proportionally to the full width,
 * so wrapping never leaves a ragged right edge.
 */
export function wrapIntoRows(
  items: PrintItem[],
  availableWidthPx: number,
  gapPx: number,
): PrintRow[] {
  const rows: PrintItem[][] = [];
  let used = 0;
  items.forEach(item => {
    const current = rows[rows.length - 1];
    if (current && used + gapPx + item.widthPx <= availableWidthPx) {
      current.push(item);
      used += gapPx + item.widthPx;
    } else {
      rows.push([item]);
      used = item.widthPx;
    }
  });

  if (rows.length <= 1) {
    return rows.map(row => ({ items: row }));
  }

  return rows.map(row => {
    const free = availableWidthPx - gapPx * (row.length - 1);
    const natural = row.reduce((sum, item) => sum + item.widthPx, 0);
    let remaining = free;
    return {
      items: row.map((item, index) => {
        const widthPx =
          index === row.length - 1
            ? remaining
            : Math.floor((item.widthPx * free) / natural);
        remaining -= widthPx;
        return { ...item, widthPx };
      }),
    };
  });
}

/** A block before its final width is known — sections come later. */
function measure(
  child: OrderedChild,
  columns: number,
  availableWidthPx: number,
  ctx: LayoutContext,
): PrintItem {
  const { widthPx, height } = choosePrintDimensions(
    child,
    columns,
    availableWidthPx,
    ctx,
  );
  return { nodeId: child.node.id, type: child.node.type, widthPx, height };
}

const labelOf = (node: DashboardNode): string | undefined => {
  const label = node.props?.title ?? node.props?.label;
  return typeof label === 'string' && label.trim() !== ''
    ? label.trim()
    : undefined;
};

/**
 * Settles a measured block: a leaf is returned as is, a container gets its
 * `sections` laid out at the width it finally got. Recursive, one level of
 * containment per call, so nesting is preserved rather than flattened.
 *
 * Sections, at the container's width minus its inset on each side:
 *
 * - `tabs` / `carousel`: every pane/slide, in authored order, each with its
 *   label — not just the one that happens to be showing.
 * - `collapsible`: its body, even while collapsed, unless the options ask
 *   to omit collapsed content (then no sections at all).
 * - anything else (e.g. `filter.bar`, an extension's container): its body.
 *
 * Each section is a flow: children in authored order, one full-width row
 * each, as on the canvas — except in a horizontal `filter.bar`, whose
 * filters sit side by side at their readable width and wrap when the row is
 * full, mirroring its `flex-wrap` on the canvas.
 */
function finalize(item: PrintItem, ctx: LayoutContext): PrintItem {
  const container = ctx.snapshot.nodes[item.nodeId];
  if (!isContainer(container)) return item;

  const innerWidthPx = item.widthPx - 2 * ctx.insetPx;
  if (innerWidthPx < 1)
    throw new Error('[print] Container nesting leaves no printable width');

  const flow = (owner: DashboardNode): PrintRow[] => {
    const ordered = resolveReadingOrder(owner, ctx.snapshot);
    const sideBySide =
      owner.type === 'filter.bar' &&
      (owner.props?.orientation ?? 'horizontal') === 'horizontal';
    const gridColumns = ctx.snapshot.gridColumns[owner.id];
    if (gridColumns !== undefined) {
      return groupIntoBands(ordered).flatMap(band =>
        wrapIntoRows(
          band.map(child => measure(child, gridColumns, innerWidthPx, ctx)),
          innerWidthPx,
          ctx.gapPx,
        ).map(row => ({
          items: row.items.map(child => finalize(child, ctx)),
        })),
      );
    }
    if (!sideBySide) {
      return ordered.map(child => ({
        items: [finalize(measure(child, 1, innerWidthPx, ctx), ctx)],
      }));
    }
    const items = ordered.map(child => ({
      ...measure(child, 1, innerWidthPx, ctx),
      widthPx: minReadableWidth(child.node, innerWidthPx),
    }));
    return wrapIntoRows(items, innerWidthPx, ctx.gapPx).map(row => ({
      items: row.items.map(settled => finalize(settled, ctx)),
    }));
  };

  const section = (owner: DashboardNode, index: number): PrintSection => {
    const label = labelOf(owner);
    return {
      nodeId: owner.id,
      index,
      ...(label !== undefined ? { label } : {}),
      widthPx: innerWidthPx,
      rows: flow(owner),
    };
  };

  let sections: PrintSection[];
  if (
    container.type === 'collapsible' &&
    Boolean(container.props?.collapsed) &&
    ctx.collapsed === 'omit'
  ) {
    sections = [];
  } else if (SECTIONED_TYPES.has(container.type)) {
    sections = resolveReadingOrder(container, ctx.snapshot).map(
      ({ node }, index) =>
        isContainer(node)
          ? section(node, index)
          : {
              // A leaf placed directly under tabs/carousel (not expected from
              // the canvas UI, but possible through the API) prints as a body
              // of its own rather than disappearing.
              nodeId: node.id,
              index,
              widthPx: innerWidthPx,
              rows: [
                {
                  items: [
                    finalize(measure({ node }, 1, innerWidthPx, ctx), ctx),
                  ],
                },
              ],
            },
    );
  } else {
    sections = [section(container, 0)];
  }
  return { ...item, sections };
}

/** Options for `transformPrintLayout` that are not page geometry. */
export interface TransformOptions {
  /**
   * What to do with a collapsible whose `props.collapsed` is set. Default
   * `'expand'`: print hides nothing the reader could otherwise open.
   */
  collapsed?: 'expand' | 'omit';
}

/**
 * Turns a snapshot into a continuous print layout at the printable width
 * `settings` describe. Calling it again with different settings recomputes
 * everything from the same snapshot; neither the snapshot nor the canvas it
 * came from is modified.
 */
export function transformPrintLayout(
  snapshot: CanvasSnapshot,
  settings: PrintSettings,
  options: TransformOptions = {},
): PrintLayout {
  const root = snapshot.nodes[snapshot.rootId];
  if (!root) {
    throw new Error(`[print] Snapshot has no root node "${snapshot.rootId}"`);
  }

  const area = resolvePrintableArea(settings);
  const ctx: LayoutContext = {
    snapshot,
    gapPx: settings.gapPx ?? root.layout?.gap ?? DEFAULT_GAP_PX,
    rowUnitPx:
      root.layout?.rowUnit ?? settings.sourceRowUnitPx ?? DEFAULT_ROW_UNIT_PX,
    insetPx: settings.containerInsetPx ?? DEFAULT_CONTAINER_INSET_PX,
    maxHeightPx: area.contentHeightPx,
    collapsed: options.collapsed ?? 'expand',
  };
  const columns = root.layout?.columns ?? DEFAULT_COLUMNS;
  const widthPx = area.contentWidthPx;

  const rows = groupIntoBands(resolveReadingOrder(root, snapshot)).flatMap(
    band =>
      wrapIntoRows(
        band.map(child => measure(child, columns, widthPx, ctx)),
        widthPx,
        ctx.gapPx,
      ).map(row => ({ items: row.items.map(item => finalize(item, ctx)) })),
  );

  return { version: PRINT_CONTRACT_VERSION, area, gapPx: ctx.gapPx, rows };
}

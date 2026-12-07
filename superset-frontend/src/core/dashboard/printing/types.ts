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

import type { dashboard as dashboardApi } from '@apache-superset/core';
import type { ResolvedFilter } from '../filterVocabulary';

export type DashboardNode = dashboardApi.DashboardNode;

/** Bumped whenever a consumer would need to change to read a document. */
export const PRINT_CONTRACT_VERSION = 1;
export type PrintReadiness = 'loading' | 'ready' | 'failed';

/**
 * One source's live value on `dashboard.VALUE_CHANGED_EVENT` at capture time,
 * in the existing `FilterValueChangedPayload` shape. Scope is deliberately
 * not resolved here: the source node's own `props.scope` is already part of
 * the captured node tree, and applying it is `collectActiveFilters`'s job.
 */
export interface CapturedFilterValue {
  sourceNodeId: string;
  sourceType: string;
  selection: unknown;
  resolved: ResolvedFilter | null;
}

/**
 * A frozen, detached copy of the Canvas document plus its live filter
 * values. `nodes` mirrors `DashboardProvider`'s own flat map: every node
 * reachable from `rootId`, keyed by id, each keeping its `children` order.
 */
export interface CanvasSnapshot {
  version: typeof PRINT_CONTRACT_VERSION;
  rootId: string;
  nodes: Record<string, DashboardNode>;
  filters: CapturedFilterValue[];
}

/** Named physical paper sizes, in millimetres (portrait). */
export type PaperSizeName = 'A4' | 'Letter' | 'Legal' | 'A3' | 'Tabloid';

export interface PaperSizeMm {
  widthMm: number;
  heightMm: number;
}

export interface MarginsMm {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

/**
 * Page settings as the author chooses them, in physical units. Converted to
 * CSS pixels once, by `resolvePrintableArea`, before any layout happens.
 */
export interface PrintSettings {
  paper: PaperSizeName | PaperSizeMm;
  orientation: 'portrait' | 'landscape';
  marginsMm: MarginsMm;
  /** Spacing between neighbouring blocks, in CSS px. Default 16. */
  gapPx?: number;
  /**
   * Pixel height of one root-grid row track when the root's layout leaves
   * `rowUnit` unset. The canvas derives it from the theme
   * (`theme.sizeUnit * 8`, see `resolveGridMetrics`); pass that value to
   * match it exactly. Default 32.
   */
  sourceRowUnitPx?: number;
  /**
   * Horizontal inset a container's own chrome takes on each side of its
   * content, in CSS px. Default 16 (the flow area's own padding).
   */
  containerInsetPx?: number;
}

/** The printable area, in CSS px (1px = 1/96in). */
export interface PrintableArea {
  pageWidthPx: number;
  pageHeightPx: number;
  marginsPx: MarginsMm;
  contentWidthPx: number;
  contentHeightPx: number;
}

/**
 * How tall a block is in print.
 *
 * `fixed`: the renderer gives the block exactly `px` (charts, tiles — things
 * that fill whatever box they get). `content`: the block grows to fit what
 * it renders (text, tables, containers).
 */
export type PrintHeight =
  | { policy: 'fixed'; px: number }
  | { policy: 'content' };

/** One block in print, placed side by side with the others in its row. */
export interface PrintItem {
  nodeId: string;
  type: string;
  widthPx: number;
  height: PrintHeight;
  /**
   * Containers only (always present on one, possibly empty): each
   * pane/slide, or the container's single body, in authored order.
   */
  sections?: PrintSection[];
}

/** Blocks laid out left to right, `gapPx` apart. */
export interface PrintRow {
  items: PrintItem[];
}

/**
 * One area inside a container: a tab pane, a carousel slide, or the single
 * body of any other container. `label` is the authored one, when there is
 * one; `index` lets the renderer apply its own localized fallback
 * ("Tab 2") the same way the canvas does.
 */
export interface PrintSection {
  nodeId: string;
  index: number;
  label?: string;
  widthPx: number;
  rows: PrintRow[];
}

/** A continuous, unpaginated layout at one printable width. */
export interface PrintLayout {
  version: typeof PRINT_CONTRACT_VERSION;
  area: PrintableArea;
  gapPx: number;
  rows: PrintRow[];
}

/** JSON body shared by PDF generation and temporary snapshot retrieval. */
export interface CanvasPdfRequest {
  snapshot: CanvasSnapshot;
  layout: PrintLayout;
  title?: string | null;
}

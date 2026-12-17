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

import type { ScopeValues } from '../CanvasGrid';
import type { CanvasDefinitionResult } from '../types';

export const PRINT_CONTRACT_VERSION = 2;

export interface DashboardNode {
  id: string;
  type: string;
  props?: Record<string, unknown>;
  layout?: {
    columns?: number;
    gap?: number;
    rowUnit?: number;
    col?: number;
    row?: number;
    colSpan?: number;
    rowSpan?: number;
  };
  children?: string[];
  style?: Record<string, unknown>;
}

/** Server-authorized content frozen when a generation job is submitted. */
export interface CanvasSnapshot {
  version: number;
  rootId: string;
  nodes: Record<string, DashboardNode>;
  placements: CanvasDefinitionResult['placements'];
  gridColumns: CanvasDefinitionResult['gridColumns'];
  colors: CanvasDefinitionResult['definition']['settings']['colors'];
  filters: Array<{ sourceNodeId: string; value: unknown; targets: string[] }>;
  jobId?: string;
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
  { policy: 'fixed'; px: number } | { policy: 'content' };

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

/** Only identities and runtime state cross the submission boundary. */
export interface CanvasPdfRequest {
  canvasId: number;
  revision: number;
  snapshotId?: string;
  values: ScopeValues;
  settings: PrintSettings;
}
export interface CanvasPrintSession {
  widgetTitles: Record<string, string>;
  widgetTypes: Record<string, string>;
  canvasId: number;
  revision: number;
  values: ScopeValues;
  title: string;
  sourceRowUnitPx: number;
}
export type PrintReadiness = 'loading' | 'ready' | 'failed';
export interface PrintDocument {
  snapshot: CanvasSnapshot;
  settings: PrintSettings;
  title: string;
}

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
import type Subject from 'src/types/Subject';
import type { VersionMeta } from 'src/features/versionHistory/types';

export interface GridPlacement {
  col: number;
  row: number;
  colSpan: number;
  rowSpan: number;
}

/**
 * What a pointer gesture on a widget is doing to it: moving it whole, or
 * changing its span from one of its corners.
 *
 * Shared because the two readings differ in what a drop can mean -- a move
 * onto a widget can trade places with it, growing one over it cannot -- and
 * both `CanvasGridSurface` and `dragStates` have to agree on that.
 */
export type GestureKind = 'move' | 'resize';

/**
 * A child's *stored* layout, as opposed to the rectangle it resolved to. Any
 * field may be absent: an auto-placed child has no `col`/`row` at all.
 */
export interface GridLayout {
  col?: number;
  row?: number;
  colSpan?: number;
  rowSpan?: number;
}

/**
 * The span limits a widget declares. Absent limits are open; the client
 * clamps to these so a drag or resize can't produce a layout the server
 * would reject.
 */
export interface SpanConstraints {
  minColSpan?: number;
  maxColSpan?: number;
  minRowSpan?: number;
  maxRowSpan?: number;
  /** The widget's natural size, for a move onto a differently laid out grid. */
  defaultColSpan?: number;
  defaultRowSpan?: number;
}

interface CanvasNodeBase {
  layout: Record<string, unknown>;
  children?: string[];
}

/** A placement of a widget entity, by UUID. */
export interface PersistedCanvasNode extends CanvasNodeBase {
  widgetId: string;
  widgetType?: never;
  schemaVersion?: never;
  props?: never;
}

/** A placement holding a structural widget (a container or text). */
export interface InlineCanvasNode extends CanvasNodeBase {
  widgetType: string;
  schemaVersion: number;
  props: Record<string, unknown>;
  widgetId?: never;
}

export type CanvasNode = PersistedCanvasNode | InlineCanvasNode;

export interface CanvasDefinition {
  version: number;
  root: {
    layout: { columns: number; gap: number; rowUnit: number };
    children: string[];
  };
  nodes: Record<string, CanvasNode>;
  interactions: {
    filters: Record<string, unknown>;
    crossFilters: Record<string, unknown>;
    customizations: Record<string, unknown>;
  };
  settings: CanvasSettings;
}

export interface CanvasSettings {
  refresh: { interval: number; stagger: number; exempt: string[] };
  colors: { scheme?: string; labelColors: Record<string, string> };
  display: {
    showTimestamps: boolean;
    titleAlign?: 'left' | 'center' | 'right';
    hiddenTitles?: string[];
  };
  crossFilters: { enabled: boolean };
}

/** `GET /api/v1/canvas/<id>/definition` */
export interface CanvasDefinitionResult {
  version: number;
  revision: number;
  /** The canvas a draft belongs to; only the draft route sets it. */
  canvasId?: number;
  definition: CanvasDefinition;
  /** Filter node id -> node ids it drives. */
  filterScopes: Record<string, string[]>;
  /** Cross-filter source node id -> node ids it drives; empty when off. */
  crossFilterScopes: Record<string, string[]>;
  /** Customization node id -> node ids it drives. */
  customizationScopes: Record<string, string[]>;
  /** Node id -> node ids its events of any other kind reach. */
  eventScopes: Record<string, string[]>;
  /** Resolved grid placement of every node on a grid. */
  placements: Record<string, GridPlacement>;
  /**
   * The stored layout of every node on a grid, which the server resolves
   * placement from. Not derivable from `placements`: an auto-placed node has
   * no stored `col`/`row`, and a collided node's stored `row` is the
   * pushed-down one. A drag preview has to resolve from these to agree with
   * the write that follows.
   */
  layouts: Record<string, GridLayout>;
  /**
   * Each grid's children in reading order, keyed by the container's node id
   * (the root grid under `"root"`). Reading order decides which widget yields
   * to which, and a `place` rewrites it when a drop lands on an earlier
   * sibling, so a drag preview has to resolve against the server's order
   * rather than the one the definition was fetched with.
   */
  childOrder: Record<string, string[]>;
  /** Node id -> widget type, for nodes whose widget resolves. */
  widgetTypes: Record<string, string>;
  /** Grid container node id -> its column count. */
  gridColumns: Record<string, number>;
  /**
   * Node id -> rows the container keeps above its grid for its own chrome.
   * Validation grows a container to its children's extent plus this, so a
   * client previewing a drop grows it the same way; see `fitContainers`.
   */
  chromeRows?: Record<string, number>;
  /** Node id -> its widget's span limits, for nodes that declare any. */
  layoutConstraints: Record<string, SpanConstraints>;
  /** Node id -> the title shown above it: its widget entity's name. */
  titles?: Record<string, string>;
  /** Widget UUID -> the content of each widget entity placements hold. */
  widgets?: Record<string, StoredWidget>;
  /** Whether the current user may apply operations to this canvas. */
  canEdit: boolean;
  /** Whether the current user has a draft of this canvas open, which Edit resumes. */
  openDraft?: boolean;
  /**
   * Whether the draft has a step to go back to, or one to put back. Only a
   * draft has history, so these are absent on the published canvas.
   */
  canUndo?: boolean;
  canRedo?: boolean;
  /** What the draft holds, newest first, for the banner's list. */
  changes?: DraftChange[];
  /**
   * Whether the draft holds nothing at all, which is what decides whether
   * there is anything to save.
   *
   * Not the same as an empty `changes` list: an operation with no node to
   * name it after -- a canvas setting -- is a step that took effect and lists
   * nothing, and a draft that only changed a setting must still be saveable.
   * Undo takes a step back off, so undoing to the start sets this.
   */
  empty?: boolean;
}

/** One change in a draft, as the banner lists it. */
export interface DraftChange {
  /** What was done, which is also the word the entry is tagged with. */
  kind: 'new' | 'removed' | 'moved' | 'resized' | 'edited';
  /** The node it was done to; look its name up in `titles`. */
  nodeId: string;
  /** Who asked for it. */
  by: 'user' | 'ai';
}

/**
 * `GET /api/v1/canvas/draft/notes` -- what a widget the draft would save asks
 * its editor to know before saving, as its widget type words it. Plain text.
 */
export interface DraftSaveNotes {
  widgetId: string;
  name: string;
  notes: string[];
}

/** A widget entity's content, as a canvas renders it. */
export interface StoredWidget {
  widgetType: string;
  schemaVersion: number;
  name: string;
  props: Record<string, unknown>;
}

/**
 * `PATCH /api/v1/canvas/<id>/definition` — the revision the write produced
 * and the placements resolved from it, so a client that just moved a widget
 * renders the server's collision push-down without refetching.
 */
export interface ApplyOperationsResult {
  revision: number;
  ops: Record<string, unknown>[];
  placements: Record<string, GridPlacement>;
  /**
   * The stored layouts the write produced. A write can change a node's stored
   * layout without being asked to: a collided sibling is pushed down and its
   * new `row` is written back. Without these the next drag's preview would
   * resolve from a layout the server has already moved on from.
   */
  layouts: Record<string, GridLayout>;
  /**
   * The reading order the write produced. A `place` reorders the parent's
   * children so the dropped widget wins the spot it landed on, so this
   * changes without being asked to, exactly as `layouts` does.
   */
  childOrder: Record<string, string[]>;
  widgetTypes: Record<string, string>;
  gridColumns: Record<string, number>;
  /**
   * Node id -> rows the container keeps above its grid for its own chrome.
   * Validation grows a container to its children's extent plus this, so a
   * client previewing a drop grows it the same way; see `fitContainers`.
   */
  chromeRows?: Record<string, number>;
  layoutConstraints: Record<string, SpanConstraints>;
  /**
   * The scopes the write resolved, as the definition route returns them. A
   * scope follows the tree, so a `move` changes them without being asked to,
   * exactly as `childOrder` does.
   */
  filterScopes: Record<string, string[]>;
  crossFilterScopes: Record<string, string[]>;
  customizationScopes: Record<string, string[]>;
  eventScopes: Record<string, string[]>;
  /**
   * What the draft lists as changed and whether it holds anything, from a
   * write against a draft. Absent on a write to a published canvas, which
   * has no draft to summarise.
   */
  changes?: DraftChange[];
  empty?: boolean;
}

/** A row of `GET /api/v1/canvas/`. */
export interface CanvasObject {
  id: number;
  uuid: string;
  title: string;
  description?: string | null;
  url: string;
  slug?: string | null;
  certified_by?: string | null;
  certification_details?: string | null;
  changed_on_delta_humanized?: string;
  changed_by?: { id: number; first_name: string; last_name: string } | null;
  editors?: Subject[];
  viewers?: Subject[];
  /** The caller has unsaved changes to it in an open draft. */
  openDraft?: boolean;
  /** Whether the current user may change it, as the canvas page's `canEdit`. */
  can_edit?: boolean;
}

/** `GET /api/v1/canvas/<id>`. */
export interface CanvasMetadata {
  id: number;
  uuid: string;
  title: string;
  description?: string | null;
  slug?: string | null;
  css?: string | null;
  certified_by?: string | null;
  certification_details?: string | null;
  theme?: { id: number; theme_name: string; json_data: string } | null;
  editors?: Subject[];
  viewers?: Subject[];
}

/** `GET /api/v1/canvas/<uuid>/versions/<version_uuid>/` */
export interface CanvasVersionSnapshot {
  title: string | null;
  /** The version's definition, rendered like the definition route's. */
  rendered: CanvasDefinitionResult;
  _version: VersionMeta;
}

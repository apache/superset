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

import { useCallback, useEffect, useRef, useState } from 'react';
import { getClientErrorObject, SupersetClient } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import {
  Logger,
  LOG_ACTIONS_CANVAS_EDIT_LAYOUT,
  LOG_ACTIONS_CANVAS_WRITE_LAYOUT,
} from 'src/logger/LogUtils';
import { DRAFT_TOKEN_HEADER } from './useCanvasDefinition';
import { useCanvasLogger } from './useCanvasLogger';
import { type PlaceOp, replayPlacements, swapPlacements } from './resolveGrid';
import type {
  ApplyOperationsResult,
  CanvasDefinitionResult,
  GridLayout,
  GridPlacement,
  SpanConstraints,
  DraftChange,
} from './types';

/**
 * How a layout change was made. Carried for telemetry only, and deliberately
 * its own vocabulary rather than the surface's `GestureKind`: that one calls a
 * pointer drag a "move", which would collide with the `move` *operation* in
 * the same event and make the data ambiguous to read.
 */
export type LayoutGesture = 'drag' | 'resize' | 'keyboard' | 'menu';

const UNDONE = () =>
  t('This canvas changed while you were editing, so your change was undone.');

/** The same widget was changed elsewhere, such as in another tab, meanwhile. */
const REPLACED = (names: string) =>
  t(
    '%s also changed elsewhere while you were editing; your change replaced it.',
    names,
  );

const samePlacement = (a: GridPlacement, b: GridPlacement) =>
  a.col === b.col &&
  a.row === b.row &&
  a.colSpan === b.colSpan &&
  a.rowSpan === b.rowSpan;

/** The root grid's key in `childOrder`; see `CanvasGrid`. */
const ROOT_NODE_ID = 'root';

/**
 * A pending write for one node.
 *
 * A drag within a grid replaces the node's layout; a drag into another grid
 * reparents it as well, which the server takes as a different operation.
 * Either way the node ends up somewhere, so both queue and coalesce the same.
 */
export type LayoutWrite =
  | { kind: 'place'; layout: GridPlacement }
  | { kind: 'move'; parent: string; index: number; layout: GridPlacement }
  | {
      kind: 'swap';
      partner: string;
      layout: GridPlacement;
      /**
       * Where the partner is shown going. Not sent -- the server works both
       * sides out from the exchange -- but the drop has to hold still while
       * the write is in flight, and this is what was already on screen.
       */
      partnerLayout: GridPlacement;
    }
  | { kind: 'remove' }
  /**
   * Even out row heights and close gaps on every grid. Not optimistic: the
   * response carries where everything settles. Queued under `root`, which no
   * placement can be named.
   */
  | { kind: 'tidy' };

const asOperation = (id: string, write: LayoutWrite) => {
  if (write.kind === 'remove') return { op: 'remove', id };
  if (write.kind === 'tidy') return { op: 'tidy' };
  // One operation, not two places: the grid is resolved after every
  // operation, so sent apart the second would be decided against the grid the
  // first left behind -- which is not the grid either was chosen against.
  if (write.kind === 'swap') return { op: 'swap', id, partner: write.partner };
  return write.kind === 'place'
    ? { op: 'place', id, layout: write.layout }
    : {
        op: 'move',
        id,
        parent: write.parent,
        index: write.index,
        layout: write.layout,
      };
};

/**
 * The placements a write puts on screen before it returns: the node's own,
 * and for a swap the partner's too, since one operation moves both.
 */
const shownBy = (entries: Iterable<[string, LayoutWrite]>) =>
  [...entries].flatMap(([id, write]): [string, GridPlacement][] => {
    if (write.kind === 'remove' || write.kind === 'tidy') return [];
    if (write.kind === 'swap') {
      return [
        [id, write.layout],
        [write.partner, write.partnerLayout],
      ];
    }
    return [[id, write.layout]];
  });

/** The same map without the nodes a write takes away. */
const without = <T>(
  entries: Record<string, T>,
  gone: ReadonlySet<string>,
): Record<string, T> =>
  gone.size === 0
    ? entries
    : Object.fromEntries(
        Object.entries(entries).filter(([nodeId]) => !gone.has(nodeId)),
      );

/** Nothing removed: one frozen instance, so an idle render keeps its identity. */
const NONE_REMOVED: ReadonlySet<string> = new Set();

/** The newest layout this client knows of, and the revision it belongs to. */
interface AppliedLayout {
  revision: number;
  placements: Record<string, GridPlacement>;
  /** The stored layouts behind `placements`; see `CanvasLayout.layouts`. */
  layouts: Record<string, GridLayout>;
  /** Reading order per grid; see `CanvasLayout.childOrder`. */
  childOrder: Record<string, string[]>;
  /** Span limits per node; see `CanvasLayout.layoutConstraints`. */
  layoutConstraints: Record<string, SpanConstraints>;
  /**
   * Which nodes each filter, cross-filter and customization drives.
   *
   * A scope follows the tree: a chart dragged from one group into another is
   * driven by the second group's filters, not the first's. The write returns
   * the resolved maps, and without them the chart renders in its new place
   * while still querying with its old group's filter -- until a refetch,
   * which a canvas with polling off never makes.
   */
  scopes: Scopes;
}

/** The scope maps a definition resolves, by response key. */
interface Scopes {
  filterScopes: Record<string, string[]>;
  crossFilterScopes: Record<string, string[]>;
  customizationScopes: Record<string, string[]>;
  eventScopes: Record<string, string[]>;
}

/**
 * `order` with every widget that is being carried to another grid already in
 * the grid it is going to.
 *
 * Only a `move`, which names its container and its place in it; a `place` is
 * reordered within its own grid by `settledBy`.
 */
const carriedTo = (
  order: Record<string, string[]>,
  entries: [string, LayoutWrite][],
): Record<string, string[]> => {
  const moves = entries.filter(([, entry]) => entry.kind === 'move');
  if (moves.length === 0) return order;

  const next: Record<string, string[]> = {};
  Object.entries(order).forEach(([parent, children]) => {
    next[parent] = [...children];
  });
  moves.forEach(([id, entry]) => {
    if (entry.kind !== 'move') return;
    Object.keys(next).forEach(parent => {
      next[parent] = next[parent].filter(child => child !== id);
    });
    const into = next[entry.parent] ?? [];
    into.splice(Math.min(entry.index, into.length), 0, id);
    next[entry.parent] = into;
  });
  return next;
};

/**
 * Where the grids these writes touch settle, by the rules the server applies.
 *
 * The widget that moved is sent as its own layout, so the server stores
 * exactly that. The ones it pushes aside are the server's to place, and their
 * new positions only come back with the response -- so showing the mover
 * alone left them snapping back to where they had been for a round trip,
 * having just been watched moving aside under the pointer.
 *
 * Settled from the very operations being sent, which is what makes this the
 * write's own answer rather than a second guess at it. The placements and the
 * reading order they were resolved in, which the server reorders the same
 * way; not what gets *stored* for a pushed sibling, which is the server's to
 * say, and an auto-placed one has no column of its own to be given here.
 */
const settledBy = (
  entries: [string, LayoutWrite][],
  order: Record<string, string[]>,
  layouts: Record<string, GridLayout>,
  columnsOf: (parentId: string) => number | undefined,
  constraints: Record<string, SpanConstraints>,
): {
  placements: Record<string, GridPlacement>;
  order: Record<string, string[]>;
  /** Each placed node's layout as the server stores it; see `dropIntoRow`. */
  layouts: Record<string, GridLayout>;
} => {
  const parentOf = (nodeId: string) =>
    Object.keys(order).find(parent => order[parent].includes(nodeId));
  const places = new Map<string, PlaceOp[]>();
  const settled: Record<string, GridPlacement> = {};
  const stored: Record<string, GridLayout> = {};
  // Copied only once a grid's order actually changes, so a write that
  // reorders nothing keeps the map's identity and re-renders no grid for it.
  let reordered: Record<string, string[]> | undefined;
  const reorder = (parent: string, next: string[]) => {
    const current = order[parent];
    if (next.every((id, index) => current[index] === id)) return;
    reordered = { ...(reordered ?? order), [parent]: next };
  };

  entries.forEach(([nodeId, entry]) => {
    const parent = parentOf(nodeId);
    const columns = parent === undefined ? undefined : columnsOf(parent);
    if (parent === undefined || columns === undefined) return;
    if (entry.kind === 'place') {
      places.set(parent, [
        ...(places.get(parent) ?? []),
        { nodeId, layout: entry.layout },
      ]);
    } else if (entry.kind === 'swap') {
      const swapped = swapPlacements(
        order[parent],
        layouts,
        columns,
        nodeId,
        entry.partner,
      );
      Object.assign(settled, swapped.placements);
      reorder(parent, swapped.order);
    }
  });

  places.forEach((ops, parent) => {
    const columns = columnsOf(parent);
    if (columns === undefined) return;
    const replayed = replayPlacements(
      order[parent],
      layouts,
      columns,
      ops,
      constraints,
    );
    Object.assign(settled, replayed.placements);
    Object.assign(stored, replayed.layouts);
    reorder(parent, replayed.order);
  });

  // Carried to another grid: settled there as its arrival was previewed, at
  // the height of the row it lands on (`move` has no layout of its own there
  // to keep). `carriedTo` gives it its place in the order.
  entries.forEach(([nodeId, entry]) => {
    if (entry.kind !== 'move' || entry.parent === parentOf(nodeId)) return;
    const columns = columnsOf(entry.parent);
    if (columns === undefined) return;
    const replayed = replayPlacements(
      order[entry.parent] ?? [],
      layouts,
      columns,
      [{ nodeId, layout: entry.layout }],
      constraints,
    );
    Object.assign(settled, replayed.placements);
    Object.assign(stored, replayed.layouts);
  });
  return { placements: settled, order: reordered ?? order, layouts: stored };
};

/**
 * Each grid's column count, the root's included. Absent on a response that
 * carries no definition, and on a container that is not a grid: neither can
 * be settled locally.
 */
const columnsIn = (
  source: Pick<CanvasDefinitionResult, 'definition' | 'gridColumns'>,
) => {
  const root = source.definition?.root?.layout?.columns;
  const grids = source.gridColumns;
  return (parent: string): number | undefined =>
    parent === ROOT_NODE_ID ? root : grids?.[parent];
};

const scopesOf = (source: Scopes): Scopes => ({
  filterScopes: source.filterScopes,
  crossFilterScopes: source.crossFilterScopes,
  customizationScopes: source.customizationScopes,
  eventScopes: source.eventScopes,
});

export interface CanvasLayout {
  /** Placements to render: the newest local ones, else the server's. */
  placements: Record<string, GridPlacement>;
  /**
   * The stored layouts behind those placements, which is what the server
   * resolves from. Kept in step with every write rather than read from the
   * fetched definition: a write can change a node's stored layout without
   * being asked to, since a collided sibling is pushed down and its new `row`
   * written back. A drag preview resolving from the fetched layouts would
   * then disagree with the server until the next refetch.
   */
  layouts: Record<string, GridLayout>;
  /**
   * Each grid's children in reading order, kept in step with every write for
   * the same reason as `layouts`: a `place` reorders the parent's children so
   * the dropped widget wins the spot it landed on. A preview resolving against
   * the fetched order would put the neighbours somewhere the server does not,
   * and they would jump on release.
   */
  childOrder: Record<string, string[]>;
  /**
   * Each node's span limits, kept in step with every write for the same
   * reason as `layouts` and `childOrder`. A container's row minimum comes
   * from the rows its children occupy, so it moves whenever they do: a child
   * grown from four rows to eight raises its container's minimum, and a
   * client still clamping to four would send a span the server replaces.
   */
  layoutConstraints: Record<string, SpanConstraints>;
  /**
   * The newest revision the server is known to hold — the one the last write
   * returned, else the one the definition was fetched at. Never an optimistic
   * guess, so it is safe to send back as the revision a request is based on
   * (a draft commit, say, which requires an exact match).
   */
  revision: number;
  /**
   * Whether a layout write is in flight or queued, so `revision` is about to
   * move. A caller that sends `revision` to the server — publishing a draft —
   * must wait for this to clear, or it names a revision that is already stale
   * and loses the writes that had not landed.
   */
  saving: boolean;
  /** Persist a node's new placement. A no-op when the user can't edit. */
  place: (nodeId: string, placement: GridPlacement) => void;
  /**
   * Exchange two widgets' places, in one operation. A drop landing squarely
   * on one widget takes its slot and gives up its own; the server decides
   * where each ends up, so the two cannot disagree.
   */
  swap: (
    nodeId: string,
    placement: GridPlacement,
    partnerId: string,
    partnerPlacement: GridPlacement,
  ) => void;
  /**
   * Persist a node moving into another container, at `index` in its reading
   * order and `placement` in its grid. A no-op when the user can't edit.
   */
  /** Takes a widget off the canvas. Undo in the draft puts it back. */
  remove: (nodeId: string) => void;
  /**
   * Tidies up the whole layout in one undoable step: each row's widgets take
   * its tallest height, except one with others stacked under it, then every
   * gap closes upward.
   */
  tidy: () => void;
  /** Removed here, but still in the definition the grid renders from. */
  removed: ReadonlySet<string>;
  move: (
    nodeId: string,
    parent: string,
    index: number,
    placement: GridPlacement,
  ) => void;
  /**
   * Which nodes each filter, cross-filter, customization and event drives,
   * kept in step with every write for the same reason as `childOrder`: a
   * reparented widget is driven by its new container's filters, and a scope
   * read from the fetched definition would keep it on its old one's.
   *
   * All four, not three: events were left reading the fetched definition, so
   * a widget dragged into a group went on listening to the group it came
   * from until a refetch -- which a canvas with polling off never makes.
   */
  filterScopes: Record<string, string[]>;
  crossFilterScopes: Record<string, string[]>;
  customizationScopes: Record<string, string[]>;
  eventScopes: Record<string, string[]>;
  /**
   * What the draft lists as changed, and whether it holds anything at all.
   *
   * From the last write rather than the fetched definition, which does not
   * catch up until the next poll: a widget would otherwise wear the tag of
   * whatever was last done to it for seconds after being changed.
   */
  changes?: DraftChange[];
  empty?: boolean;
  /** Why the last write failed, for a dismissable notice. */
  error?: string;
  /** The placement the last write's error points at, when it names one. */
  errorAt?: string;
  dismissError: () => void;
  /** A change that went through but overrode one made elsewhere. */
  notice?: string;
  dismissNotice: () => void;
  /**
   * Take `revision` as acknowledged, for a change made outside the layout
   * writes (an undo or redo step), so the next write is based on it.
   */
  adopt: (revision: number) => void;
}

/**
 * Persists drag and resize as `place` operations.
 *
 * The moved widget appears where it was dropped straight away, then takes the
 * placements the server resolved — which may differ, since the server pushes
 * overlapping widgets down.
 *
 * Each write is based on the newest revision the server has *confirmed*, taken
 * from the previous write's response rather than from the definition. The
 * definition's revision only advances when a refetch lands, and that refetch
 * is driven by a realtime nudge; without one (no realtime service, a dropped
 * socket) it would stay put and every drag after the first would collide with
 * the user's own previous drag.
 *
 * A write while another is still in flight is queued rather than sent with a
 * revision the server hasn't reached yet, so dragging quickly coalesces into
 * one follow-up request instead of conflicting.
 */
export function useCanvasLayout(
  canvasId: number,
  result: CanvasDefinitionResult,
  reload: () => unknown,
  draftToken?: string,
): CanvasLayout {
  const log = useCanvasLogger(canvasId, { isDraft: Boolean(draftToken) });
  const [applied, setApplied] = useState<AppliedLayout>();
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();
  const [errorAt, setErrorAt] = useState<string>();
  // Mirrors `writing`/`queued` as state, since callers render against it.
  const [saving, setSaving] = useState(false);
  // Removed here but still in the fetched definition, which is what the grid
  // renders its children from. Without this the widget stays on screen, and
  // with no placement left it lands wherever auto-flow puts it.
  const [removed, setRemoved] = useState<ReadonlySet<string>>(NONE_REMOVED);
  // The revision each acknowledged removal produced. A fetch at or past it
  // that still holds the widget means the removal was undone.
  const removedAt = useRef(new Map<string, number>());
  // The definition caught up, so the set has done its job. Comparing against
  // the fetched nodes rather than clearing on any change: a poll that arrives
  // before the write lands would otherwise bring the widget back.
  useEffect(() => {
    setRemoved(current => {
      if (current.size === 0) return current;
      const left = [...current].filter(nodeId => {
        const at = removedAt.current.get(nodeId);
        const kept =
          nodeId in result.placements &&
          (at === undefined || result.revision < at);
        if (!kept) removedAt.current.delete(nodeId);
        return kept;
      });
      return left.length === current.size ? current : new Set(left);
    });
  }, [result.placements, result.revision]);

  const { revision, canEdit } = result;

  // Last revision the server acknowledged. Never an optimistic guess, so a
  // write is never based on a revision the server hasn't reached.
  const confirmed = useRef<number>();
  // A revision an undo or redo moved the draft to, for a write made before
  // the refetch shows it. Kept apart from `confirmed`: the revision this hook
  // reports stays the one on screen, which is how the page knows the step
  // hasn't landed yet.
  const adopted = useRef<number>();
  // The definition's own revision, for the write that hasn't had a response
  // yet (first drag after a load or a refetch).
  const fetched = useRef(revision);
  const writing = useRef(false);
  // Newest intent per node while a write is in flight; sent as one batch.
  const queued = useRef(new Map<string, LayoutWrite>());
  // A gesture a 409 reverted, reapplied once the refetch has the newer draft.
  // `settled` says the refetch has ended, moved the revision or not.
  const retry = useRef<{
    entries: [string, LayoutWrite][];
    after: number;
    settled: boolean;
    /** Where this client last knew each retried node to be. */
    before: Record<string, GridPlacement>;
  }>();
  const retrying = useRef(false);
  // What the retry replaced, said once the retry lands rather than before.
  const replacedNotice = useRef<string>();
  // Bumped when a refetch ends, for the retry below to run again.
  const [refetched, setRefetched] = useState(0);
  // The definition's placements, for an optimistic view that has no newer
  // local layout to build on.
  const fetchedPlacements = useRef(result.placements);
  const fetchedLayouts = useRef(result.layouts);
  const fetchedOrder = useRef(result.childOrder);
  const fetchedConstraints = useRef(result.layoutConstraints);
  const fetchedScopes = useRef(scopesOf(result));
  const fetchedColumns = useRef(columnsIn(result));
  /**
   * What the last write said about the draft as a whole, rather than about
   * any one node: what it now lists as changed, and whether it holds anything
   * at all.
   *
   * Kept here because a write is the only thing that changes them and the
   * fetched definition does not catch up until the next poll -- five seconds
   * by default. Left to that, a widget wore the tag of whatever was done to
   * it last time for several seconds after being resized, and Save stayed
   * dark for the same stretch after the first change of a session.
   *
   * Deliberately not optimistic: only the server knows how it summarised an
   * operation, so these wait for the response rather than guessing, which
   * costs a round trip instead of a poll.
   */
  const [told, setTold] = useState<{
    revision: number;
    changes?: DraftChange[];
    empty?: boolean;
  }>();

  // The last layout the server acknowledged, without any optimistic overlay.
  // A failed write falls back to this rather than to the fetched definition,
  // which may be several acknowledged drags behind.
  const acknowledged = useRef<AppliedLayout>();

  useEffect(() => {
    fetched.current = revision;
    fetchedPlacements.current = result.placements;
    fetchedLayouts.current = result.layouts;
    fetchedOrder.current = result.childOrder;
    fetchedConstraints.current = result.layoutConstraints;
    fetchedScopes.current = scopesOf(result);
    fetchedColumns.current = columnsIn(result);
  }, [
    revision,
    result.placements,
    result.layouts,
    result.childOrder,
    result.layoutConstraints,
    result.filterScopes,
    result.crossFilterScopes,
    result.customizationScopes,
    result.eventScopes,
    result.definition,
    result.gridColumns,
  ]);

  // Which surface this state belongs to. A request already in flight when the
  // surface changes still returns, and its response has to be dropped rather
  // than written over the new surface's.
  const generation = useRef(0);

  useEffect(() => {
    // A different canvas, or switching between a draft and the published
    // canvas, shares none of this state -- a draft counts its own revisions
    // from zero, so a revision confirmed on one surface means nothing on the
    // other.
    generation.current += 1;
    confirmed.current = undefined;
    adopted.current = undefined;
    acknowledged.current = undefined;
    writing.current = false;
    queued.current.clear();
    retry.current = undefined;
    removedAt.current.clear();
    setRemoved(NONE_REMOVED);
    setApplied(undefined);
    // `told` above all: a new draft counts from zero, so the revision the
    // last one reached is always the greater of the two and what it held
    // would win every comparison -- a fresh draft opening with the previous
    // one's list of changes, and Save lit up over an empty draft.
    setTold(undefined);
    setError(undefined);
    setErrorAt(undefined);
    setSaving(false);
  }, [canvasId, draftToken]);

  // The revision the next write is based on: the newest the server is known
  // to have reached, by a fetch, a write of ours or an undo or redo.
  const baseRevision = useCallback(
    () =>
      Math.max(fetched.current, confirmed.current ?? 0, adopted.current ?? 0),
    [],
  );

  const send = useCallback(
    (ops: Map<string, LayoutWrite>) => {
      writing.current = true;
      setSaving(true);
      // The surface this write belongs to, as of now. Everything below runs
      // after the response, by which time the user may have published or
      // discarded the plan, or navigated to another canvas.
      const era = generation.current;
      const isRetry = retrying.current;
      retrying.current = false;
      const replacedOnSuccess = isRetry ? replacedNotice.current : undefined;
      replacedNotice.current = undefined;
      const startedAt = Logger.getTimestamp();
      const base = baseRevision();
      const placeOps = [...ops].map(([id, write]) => asOperation(id, write));
      // While a draft is open the layout belongs to the draft, not the
      // published canvas: same operations, but its own route, its own
      // revision field, and the token that authorizes it.
      const target = draftToken
        ? {
            endpoint: '/api/v1/canvas/draft',
            headers: { [DRAFT_TOKEN_HEADER]: draftToken },
            jsonPayload: { revision: base, ops: placeOps },
          }
        : {
            endpoint: `/api/v1/canvas/${canvasId}/definition`,
            jsonPayload: { base_revision: base, ops: placeOps },
          };
      SupersetClient.request({ ...target, method: 'PATCH' })
        .then(({ json }) => {
          // A response that outlived its surface. Letting it through would put
          // the old surface's revision in `confirmed`, and the new surface's
          // next write would be based on a revision it never had -- a draft
          // counts from zero, so that is a 409 or the wrong layout.
          if (era !== generation.current) return;
          log(LOG_ACTIONS_CANVAS_WRITE_LAYOUT, {
            ops: placeOps.length,
            duration: Logger.getTimestamp() - startedAt,
          });
          const written = json?.result as ApplyOperationsResult | undefined;
          if (!written) return;
          if (replacedOnSuccess) setNotice(replacedOnSuccess);
          confirmed.current = written.revision;
          ops.forEach((op, id) => {
            if (op.kind === 'remove')
              removedAt.current.set(id, written.revision);
          });
          setTold({
            revision: written.revision,
            changes: written.changes,
            empty: written.empty,
          });
          acknowledged.current = {
            revision: written.revision,
            placements: written.placements,
            layouts: written.layouts,
            childOrder: written.childOrder,
            layoutConstraints: written.layoutConstraints,
            scopes: scopesOf(written),
          };
          // Gestures queued while this write was in flight are newer than the
          // placements it resolved, so they stay on top -- otherwise the
          // widget would snap back until the follow-up request returned. The
          // view is tagged a revision ahead, which is what the follow-up will
          // produce, so a refetch of this revision doesn't drop them either.
          // A queued removal carries no placement of its own; it is still
          // sent as an operation, and the response settles what is left.
          const waiting = shownBy(queued.current);
          setApplied({
            revision: written.revision + (waiting.length > 0 ? 1 : 0),
            placements:
              waiting.length > 0
                ? { ...written.placements, ...Object.fromEntries(waiting) }
                : written.placements,
            layouts:
              waiting.length > 0
                ? { ...written.layouts, ...Object.fromEntries(waiting) }
                : written.layouts,
            // Not merged with the queued gestures: how they affect reading
            // order is the server's to decide, and the follow-up returns it.
            childOrder: written.childOrder,
            layoutConstraints: written.layoutConstraints,
            // The tree and its scopes advance together: a reparented chart
            // that kept its old group's filter would query with it.
            scopes: scopesOf(written),
          });
        })
        .catch(async response => {
          if (era !== generation.current) return;
          log(LOG_ACTIONS_CANVAS_WRITE_LAYOUT, {
            ops: placeOps.length,
            duration: Logger.getTimestamp() - startedAt,
            has_err: true,
            status: response?.status,
          });
          const reverted: [string, LayoutWrite][] = [...ops, ...queued.current];
          // Every removal this write or the queue behind it carried is undone
          // with it, so its widget has to come back on screen. Read before
          // the queue is cleared below.
          const kept = new Set(
            reverted
              .filter(([, write]) => write.kind === 'remove')
              .map(([id]) => id),
          );
          queued.current.clear();
          if (kept.size > 0) {
            kept.forEach(id => removedAt.current.delete(id));
            setRemoved(current => {
              const left = [...current].filter(id => !kept.has(id));
              if (left.length === current.size) return current;
              return left.length > 0 ? new Set(left) : NONE_REMOVED;
            });
          }
          // Back to the last layout the server acknowledged, not to the
          // fetched definition: dropping to the latter would make an earlier
          // acknowledged drag vanish from the screen until the next poll,
          // even though the server has it.
          setApplied(acknowledged.current);
          const { status } = response ?? {};
          if (status === 409) {
            // Changed elsewhere, such as by an agent in the same draft: the
            // gesture is tried once more on the refetched draft.
            if (isRetry) {
              setError(UNDONE());
            } else {
              const known =
                acknowledged.current?.placements ?? fetchedPlacements.current;
              retry.current = {
                entries: reverted,
                after: base,
                settled: false,
                before: Object.fromEntries(
                  reverted
                    .filter(([id]) => known[id])
                    .map(([id]) => [id, known[id]]),
                ),
              };
            }
            const refetch = reload();
            // A refetch that ends without moving the revision -- it failed,
            // or the server was already where the draft said -- would leave
            // the gesture waiting forever. Once it ends, the retry goes out
            // regardless; a repeat conflict then says the change was undone.
            if (retry.current && refetch instanceof Promise) {
              refetch
                .catch(() => undefined)
                .then(() => {
                  if (era !== generation.current || !retry.current) return;
                  retry.current.settled = true;
                  setRefetched(count => count + 1);
                });
            }
            return;
          }
          // Read before `getClientErrorObject` consumes the body: the issue
          // names the operation, and so the placement, it is about.
          const body =
            status === 422 && typeof response?.clone === 'function'
              ? await response
                  .clone()
                  .json()
                  .catch(() => undefined)
              : undefined;
          const { message } = await getClientErrorObject(response);
          if (era !== generation.current) return;
          const issue = Array.isArray(body?.errors)
            ? body.errors[0]
            : undefined;
          const at =
            typeof body?.operation === 'number'
              ? placeOps[body.operation]?.id
              : undefined;
          setErrorAt(typeof at === 'string' ? at : undefined);
          setError(
            status === 403
              ? t('You do not have permission to change this layout.')
              : (typeof issue?.message === 'string' && issue.message) ||
                  message ||
                  t('That change could not be saved.'),
          );
        })
        .finally(() => {
          if (era !== generation.current) return;
          writing.current = false;
          if (queued.current.size > 0) {
            const next = new Map(queued.current);
            queued.current.clear();
            // Still saving: the follow-up sets the flag again straight away.
            send(next);
          } else if (!retry.current) {
            // A gesture waiting on a 409's refetch is unsent too: Save and
            // Publish stay held until it is replayed or given up.
            setSaving(false);
          }
        });
    },
    [baseRevision, canvasId, draftToken, log, reload],
  );

  const write = useCallback(
    (
      entries: [string, LayoutWrite][],
      gesture: LayoutGesture = 'drag',
      replay = false,
    ) => {
      if (!canEdit || entries.length === 0) return;
      // One event per completed gesture. This is the seam that makes that
      // true: the four gesture APIs all funnel through here, the surface
      // calls them only on release, and a gesture that changes nothing is
      // already filtered out upstream. Logging in `send` instead would
      // under-count, because a gesture queued behind an in-flight write is
      // merged into the next batch and would never be counted on its own.
      //
      // This records intent, not outcome: the write is optimistic and can
      // still be rolled back. `canvas_write_layout` reports what the server
      // did with it.
      if (!replay) {
        log(LOG_ACTIONS_CANVAS_EDIT_LAYOUT, {
          op: entries[0][1].kind,
          gesture,
          nodes: entries.length,
        });
      }
      // Not on a replay, which may follow the notice that another gesture
      // was undone in the same pass and would wipe it before it is shown.
      if (!replay) {
        setError(undefined);
        setErrorAt(undefined);
      }
      // Show the drop straight away, built on the newest layout so an earlier
      // gesture isn't undone -- including one from this same batch, which a
      // ref read wouldn't see since refs only advance on render.
      const moved = Object.fromEntries(shownBy(entries));
      // A removed node has no placement to show; it leaves the layout here and
      // the definition when the write returns and the fetch catches up.
      const gone = new Set(
        entries
          .filter(([, entry]) => entry.kind === 'remove')
          .map(([id]) => id),
      );
      if (gone.size > 0) setRemoved(current => new Set([...current, ...gone]));
      setApplied(current => {
        const newer =
          current && current.revision > fetched.current ? current : undefined;
        const order = newer?.childOrder ?? fetchedOrder.current;
        // And where this write leaves the widgets it pushes aside, which the
        // server decides but the same rules settle here; see `settledBy`.
        // Inside the updater, where the newest state is the one in hand: a
        // gesture queued behind a write has to be settled against what the
        // one before it left, not against what the last render saw.
        const pushed = settledBy(
          entries,
          order,
          newer?.layouts ?? fetchedLayouts.current,
          fetchedColumns.current,
          newer?.layoutConstraints ?? fetchedConstraints.current,
        );
        return {
          revision: baseRevision() + 1,
          placements: without(
            {
              ...(newer?.placements ?? fetchedPlacements.current),
              // Under what the drop settled on: a target it overlaps can
              // still order it after a sibling, which pushes it off the cell
              // it asked for.
              ...moved,
              ...pushed.placements,
              // A swap shows what its gesture drew for both widgets: that
              // preview already is the exchange, and the local settle above
              // only guesses at it from stored layouts.
              ...Object.fromEntries(
                shownBy(entries.filter(([, entry]) => entry.kind === 'swap')),
              ),
            },
            gone,
          ),
          // What the server will store for each node the op sends: the
          // placement asked for, grown to its row's height on a drop. The
          // siblings it pushes keep their old stored layout until the
          // response lands.
          layouts: without(
            {
              ...(newer?.layouts ?? fetchedLayouts.current),
              ...moved,
              ...pushed.layouts,
            },
            gone,
          ),
          // In the order the placements above were settled in: anything
          // re-derived from the order in the meantime (a group grown to fit
          // the drop, the next gesture's preview) would otherwise resolve the
          // drop in its old reading position and move it.
          //
          // A widget carried to another grid names the container it is going
          // to and the place in it, and the server puts it exactly there
          // (`move` inserts at the index it is handed and reorders nothing).
          // Left to the response, the widget kept its old grid's membership
          // while wearing the new grid's placement -- which is in the new
          // grid's column units, so for a round trip it was drawn somewhere
          // neither grid had put it, and then jumped.
          childOrder: carriedTo(pushed.order, entries),
          layoutConstraints:
            newer?.layoutConstraints ?? fetchedConstraints.current,
          // Resolved from the tree, which only the server rebuilds; left as
          // it stands until the write returns the new one.
          scopes: newer?.scopes ?? fetchedScopes.current,
        };
      });
      // Queued, too, while a 409's retry waits on its refetch: sent now it
      // would be based on the revision that conflicted, and replaying the
      // retry after it would put back what this gesture just changed.
      if (writing.current || retry.current) {
        // Deleted before being set: `Map.set` on a key it already holds keeps
        // that key's original position, and this queue is sent as ordered
        // operations. The server lets a later one win a contested cell, so a
        // node moved twice while a write was in flight has to end up last or
        // its newest drop loses to a sibling it was dropped on top of.
        entries.forEach(([id, entry]) => {
          queued.current.delete(id);
          queued.current.set(id, entry);
        });
        return;
      }
      send(new Map(entries));
    },
    [baseRevision, canEdit, log, send],
  );

  // `gesture` tells a drag apart from a resize, which `kind` alone cannot:
  // both arrive as a `place`. It is carried for telemetry only and never
  // reaches the wire -- `asOperation` does not read it.
  const place = useCallback(
    (nodeId: string, placement: GridPlacement, gesture?: LayoutGesture) =>
      write([[nodeId, { kind: 'place', layout: placement }]], gesture),
    [write],
  );

  const swap = useCallback(
    (
      nodeId: string,
      placement: GridPlacement,
      partnerId: string,
      partnerPlacement: GridPlacement,
      gesture?: LayoutGesture,
    ) =>
      write(
        [
          [
            nodeId,
            {
              kind: 'swap',
              partner: partnerId,
              layout: placement,
              partnerLayout: partnerPlacement,
            },
          ],
        ],
        gesture,
      ),
    [write],
  );

  const move = useCallback(
    (
      nodeId: string,
      parent: string,
      index: number,
      placement: GridPlacement,
      gesture?: LayoutGesture,
    ) =>
      write(
        [[nodeId, { kind: 'move', parent, index, layout: placement }]],
        gesture,
      ),
    [write],
  );

  const remove = useCallback(
    (nodeId: string) => write([[nodeId, { kind: 'remove' }]], 'menu'),
    [write],
  );

  const tidy = useCallback(
    () => write([[ROOT_NODE_ID, { kind: 'tidy' }]], 'menu'),
    [write],
  );

  const dismissError = useCallback(() => {
    setError(undefined);
    setErrorAt(undefined);
  }, []);
  const dismissNotice = useCallback(() => setNotice(undefined), []);

  const adopt = useCallback((stepped: number) => {
    adopted.current = Math.max(adopted.current ?? 0, stepped);
  }, []);

  // The refetch after a 409 has landed: reapply the reverted gesture if
  // everything it names is still there, otherwise say it was undone.
  useEffect(() => {
    const pending = retry.current;
    if (!pending || (revision <= pending.after && !pending.settled)) return;
    retry.current = undefined;
    const present = (id: string) => id in result.placements;
    const fits = pending.entries.every(
      ([id, entry]) =>
        (entry.kind === 'remove' || entry.kind === 'tidy' || present(id)) &&
        (entry.kind !== 'swap' || present(entry.partner)) &&
        (entry.kind !== 'move' ||
          entry.parent === ROOT_NODE_ID ||
          present(entry.parent)),
    );
    if (!fits) setError(UNDONE());
    else {
      // The same widget moved elsewhere meanwhile: the retry wins, but not
      // silently.
      const replaced = pending.entries
        .filter(([id, entry]) => {
          if (entry.kind === 'remove' || entry.kind === 'tidy') return false;
          const was = pending.before[id];
          const now = result.placements[id];
          return Boolean(was && now && !samePlacement(was, now));
        })
        .map(([id]) => result.titles?.[id] || t('A widget'));
      if (replaced.length > 0)
        replacedNotice.current = REPLACED(replaced.join(', '));
    }
    // Gestures made while the refetch was in flight go after the retry, so
    // each node ends up where it was dropped last.
    const entries = new Map(
      fits
        ? pending.entries.filter(
            ([id, entry]) => entry.kind !== 'remove' || present(id),
          )
        : [],
    );
    queued.current.forEach((entry, id) => {
      entries.delete(id);
      entries.set(id, entry);
    });
    queued.current.clear();
    if (entries.size === 0) {
      // Nothing left to send: the write that conflicted held `saving` for it.
      if (!writing.current) setSaving(false);
      return;
    }
    retrying.current = fits;
    write([...entries], undefined, true);
  }, [revision, result.placements, result.titles, write, refetched]);

  // The definition wins once a fetch catches up to what was applied locally.
  const newer = applied && applied.revision > revision ? applied : undefined;
  const latest = told && told.revision > revision ? told : undefined;

  return {
    placements: newer?.placements ?? result.placements,
    layouts: newer?.layouts ?? result.layouts,
    childOrder: newer?.childOrder ?? result.childOrder,
    layoutConstraints: newer?.layoutConstraints ?? result.layoutConstraints,
    filterScopes: newer?.scopes.filterScopes ?? result.filterScopes,
    crossFilterScopes:
      newer?.scopes.crossFilterScopes ?? result.crossFilterScopes,
    customizationScopes:
      newer?.scopes.customizationScopes ?? result.customizationScopes,
    eventScopes: newer?.scopes.eventScopes ?? result.eventScopes,
    changes: latest?.changes ?? result.changes,
    empty: latest?.empty ?? result.empty,
    revision: Math.max(revision, confirmed.current ?? 0),
    saving,
    place,
    move,
    swap,
    remove,
    tidy,
    removed,
    error,
    errorAt,
    dismissError,
    notice,
    dismissNotice,
    adopt,
  };
}

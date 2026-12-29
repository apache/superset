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
import {
  act,
  renderHook as baseRenderHook,
  waitFor,
} from '@testing-library/react';
import { createWrapper } from 'spec/helpers/testing-library';

import fetchMock from 'fetch-mock';
import { useCanvasLayout } from './useCanvasLayout';
import type { CanvasDefinitionResult, GridPlacement } from './types';

// The hook reports each gesture through redux, so every case needs a store.
// Shadowing `renderHook` keeps that out of the ~30 call sites below.
const wrapper = createWrapper({ useRedux: true });
const renderHook: typeof baseRenderHook = (callback, options) =>
  baseRenderHook(callback, { wrapper, ...options });

const endpoint = 'glob:*/api/v1/canvas/7/definition';

const KPI: GridPlacement = { col: 1, row: 1, colSpan: 6, rowSpan: 4 };
const TREND: GridPlacement = { col: 1, row: 5, colSpan: 24, rowSpan: 8 };
const MOVED: GridPlacement = { col: 7, row: 1, colSpan: 6, rowSpan: 4 };
const QUEUED: GridPlacement = { col: 1, row: 14, colSpan: 24, rowSpan: 8 };
/** What the server resolves a queued placement to, after its push-down. */
const SETTLED: GridPlacement = { col: 1, row: 18, colSpan: 24, rowSpan: 8 };

const resultAt = (
  revision: number,
  canEdit = true,
  placements: Record<string, GridPlacement> = { kpi: KPI, trend: TREND },
) =>
  ({
    revision,
    canEdit,
    placements,
    // The stored layouts behind them. These happen to match because the
    // fixture places everything explicitly.
    layouts: placements,
    // Reverse of the natural order, so a test that asserts the server's order
    // replaced it cannot pass by accident.
    childOrder: { root: ['trend', 'kpi'] },
    // Deliberately different from what the writes below return, so a test
    // that asserts the server's limits replaced these cannot pass by accident.
    layoutConstraints: { kpi: { minRowSpan: 4 } },
    filterScopes: { f: ['kpi'] },
    crossFilterScopes: {},
    customizationScopes: {},
    eventScopes: { f: ['kpi'] },
    // Enough of a canvas to settle a write against: the grid these nodes are
    // on, and how wide it is.
    definition: { root: { layout: { columns: 24 } } },
    gridColumns: {},
    // Through `unknown`: a deliberately partial fixture, carrying only the
    // fields this hook reads.
  }) as unknown as CanvasDefinitionResult;

beforeEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

test('placements come straight from the definition before any edit', () => {
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  expect(result.current.placements).toEqual({ kpi: KPI, trend: TREND });
  expect(result.current.error).toBeUndefined();
});

test('a placement shows at once and is sent as a place op', async () => {
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.place('kpi', MOVED));

  // Shown before the server has answered.
  expect(result.current.placements.kpi).toEqual(MOVED);

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));
  const [call] = fetchMock.callHistory.calls();
  expect(call.options.method?.toUpperCase()).toBe('PATCH');
  expect(JSON.parse(call.options.body as string)).toEqual({
    base_revision: 3,
    ops: [{ op: 'place', id: 'kpi', layout: MOVED }],
  });
});

test("the server's resolved placements replace the optimistic ones", async () => {
  // The server pushed the trend down to make room, which the client never
  // guesses for itself.
  const pushed: GridPlacement = { col: 1, row: 9, colSpan: 24, rowSpan: 8 };
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: { kpi: MOVED, trend: pushed } },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() => expect(result.current.placements.trend).toEqual(pushed));
});

test('a refetch that catches up takes over from the pending view', async () => {
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const { result, rerender } = renderHook(
    ({ revision }: { revision: number }) =>
      useCanvasLayout(7, resultAt(revision), jest.fn()),
    { initialProps: { revision: 3 } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(result.current.placements.kpi).toEqual(MOVED));

  // The realtime nudge's refetch arrives at the revision the write produced,
  // so the definition is authoritative again.
  rerender({ revision: 4 });

  expect(result.current.placements).toEqual({ kpi: KPI, trend: TREND });
});

test('a failed write snaps back and explains itself', async () => {
  fetchMock.patch(endpoint, 422);
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.place('kpi', MOVED));
  expect(result.current.placements.kpi).toEqual(MOVED);

  await waitFor(() => expect(result.current.error).toBeDefined());
  expect(result.current.placements.kpi).toEqual(KPI);

  act(() => result.current.dismissError());
  expect(result.current.error).toBeUndefined();
});

test('a conflicting write reloads the canvas and reapplies the gesture', async () => {
  fetchMock.patch(endpoint, 409, { repeat: 1 });
  fetchMock.patch(endpoint, {
    result: { revision: 5, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const reload = jest.fn();
  const { result, rerender } = renderHook(
    ({ revision }: { revision: number }) =>
      useCanvasLayout(7, resultAt(revision), reload),
    { initialProps: { revision: 3 } },
  );

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() => expect(reload).toHaveBeenCalled());
  expect(result.current.error).toBeUndefined();
  // The refetch has the draft an agent moved on.
  rerender({ revision: 4 });

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));
  const [, retried] = fetchMock.callHistory.calls();
  expect(JSON.parse(retried.options.body as string)).toEqual({
    base_revision: 4,
    ops: [{ op: 'place', id: 'kpi', layout: MOVED }],
  });
  await waitFor(() => expect(result.current.placements.kpi).toEqual(MOVED));
});

test('a conflict over a widget moved elsewhere says the retry replaced it', async () => {
  // Another tab moved the KPI too; the refetch shows it where that tab left it.
  const ELSEWHERE: GridPlacement = { col: 13, row: 1, colSpan: 6, rowSpan: 4 };
  fetchMock.patch(endpoint, 409, { repeat: 1 });
  fetchMock.patch(endpoint, {
    result: { revision: 5, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const reload = jest.fn();
  const { result, rerender } = renderHook(
    ({ revision, kpi }: { revision: number; kpi: GridPlacement }) =>
      useCanvasLayout(
        7,
        {
          ...resultAt(revision, true, { kpi, trend: TREND }),
          titles: { kpi: 'Revenue' },
        },
        reload,
      ),
    { initialProps: { revision: 3, kpi: KPI } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(reload).toHaveBeenCalled());
  rerender({ revision: 4, kpi: ELSEWHERE });

  await waitFor(() => expect(result.current.notice).toContain('Revenue'));
  expect(result.current.error).toBeUndefined();
  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));

  act(() => result.current.dismissNotice());
  expect(result.current.notice).toBeUndefined();
});

test('a retry that conflicts again says only that the change was undone', async () => {
  const ELSEWHERE: GridPlacement = { col: 13, row: 1, colSpan: 6, rowSpan: 4 };
  fetchMock.patch(endpoint, 409);
  const reload = jest.fn();
  const { result, rerender } = renderHook(
    ({ revision, kpi }: { revision: number; kpi: GridPlacement }) =>
      useCanvasLayout(
        7,
        {
          ...resultAt(revision, true, { kpi, trend: TREND }),
          titles: { kpi: 'Revenue' },
        },
        reload,
      ),
    { initialProps: { revision: 3, kpi: KPI } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(reload).toHaveBeenCalled());
  rerender({ revision: 4, kpi: ELSEWHERE });

  await waitFor(() => expect(result.current.error).toBeDefined());
  expect(fetchMock.callHistory.calls()).toHaveLength(2);
  expect(result.current.notice).toBeUndefined();
});

test('a conflict elsewhere on the canvas retries without a notice', async () => {
  fetchMock.patch(endpoint, 409, { repeat: 1 });
  fetchMock.patch(endpoint, {
    result: { revision: 5, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const reload = jest.fn();
  const { result, rerender } = renderHook(
    ({ revision }: { revision: number }) =>
      useCanvasLayout(7, resultAt(revision), reload),
    { initialProps: { revision: 3 } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(reload).toHaveBeenCalled());
  rerender({ revision: 4 });

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));
  expect(result.current.notice).toBeUndefined();
});

test('a gesture made while a conflict refetches wins over the retry', async () => {
  const LATER: GridPlacement = { col: 13, row: 1, colSpan: 6, rowSpan: 4 };
  fetchMock.patch(endpoint, 409, { repeat: 1 });
  fetchMock.patch(endpoint, {
    result: { revision: 5, ops: [], placements: { kpi: LATER, trend: TREND } },
  });
  const reload = jest.fn();
  const { result, rerender } = renderHook(
    ({ revision }: { revision: number }) =>
      useCanvasLayout(7, resultAt(revision), reload),
    { initialProps: { revision: 3 } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(reload).toHaveBeenCalled());
  // Dropped again before the refetch is back: held until it is, rather than
  // sent on the revision that conflicted.
  act(() => result.current.place('kpi', LATER));
  expect(fetchMock.callHistory.calls()).toHaveLength(1);

  rerender({ revision: 4 });

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));
  expect(
    JSON.parse(fetchMock.callHistory.calls()[1].options.body as string),
  ).toEqual({
    base_revision: 4,
    ops: [{ op: 'place', id: 'kpi', layout: LATER }],
  });
  await waitFor(() => expect(result.current.saving).toBe(false));
  expect(result.current.placements.kpi).toEqual(LATER);
});

test('a drop right after an undo holds when the undo is fetched', async () => {
  fetchMock.patch(endpoint, new Promise(() => {}));
  const { result, rerender } = renderHook(
    ({ revision }: { revision: number }) =>
      useCanvasLayout(7, resultAt(revision), jest.fn()),
    { initialProps: { revision: 3 } },
  );

  // An undo stepped the canvas to revision 4 before any fetch saw it.
  act(() => result.current.adopt(4));
  act(() => result.current.place('kpi', MOVED));
  rerender({ revision: 4 });

  // The fetch is of the undo, not of this drop, which is still in flight.
  expect(result.current.placements.kpi).toEqual(MOVED);
});

test('a conflict that repeats on the reapplied gesture says so', async () => {
  fetchMock.patch(endpoint, 409);
  const reload = jest.fn();
  const { result, rerender } = renderHook(
    ({ revision }: { revision: number }) =>
      useCanvasLayout(7, resultAt(revision), reload),
    { initialProps: { revision: 3 } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
  rerender({ revision: 4 });

  await waitFor(() =>
    expect(result.current.error).toContain('changed while you were editing'),
  );
  expect(result.current.placements.kpi).toEqual(KPI);
});

test('a gesture whose widget the refetch no longer has is not reapplied', async () => {
  fetchMock.patch(endpoint, 409);
  const reload = jest.fn();
  const { result, rerender } = renderHook(
    ({ placements }: { placements: Record<string, GridPlacement> }) =>
      useCanvasLayout(
        7,
        resultAt(placements.kpi ? 3 : 4, true, placements),
        reload,
      ),
    { initialProps: { placements: { kpi: KPI, trend: TREND } } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(reload).toHaveBeenCalled());
  rerender({ placements: { trend: TREND } });

  await waitFor(() =>
    expect(result.current.error).toContain('changed while you were editing'),
  );
  expect(fetchMock.callHistory.calls()).toHaveLength(1);
});

test('saving stays set while a conflict waits on its refetch', async () => {
  fetchMock.patch(endpoint, 409, { repeat: 1 });
  fetchMock.patch(endpoint, {
    result: { revision: 5, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const reload = jest.fn();
  const { result, rerender } = renderHook(
    ({ revision }: { revision: number }) =>
      useCanvasLayout(7, resultAt(revision), reload),
    { initialProps: { revision: 3 } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(reload).toHaveBeenCalled());

  // The gesture is unsent, so a publish now would drop it.
  expect(result.current.saving).toBe(true);
  rerender({ revision: 4 });

  await waitFor(() => expect(result.current.saving).toBe(false));
  expect(fetchMock.callHistory.calls()).toHaveLength(2);
});

test('a refetch that ends without moving the revision still replays the gesture', async () => {
  fetchMock.patch(endpoint, 409, { repeat: 1 });
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  // The reload reports when it is done, as the definition hook's does.
  const reload = jest.fn(() => Promise.resolve());
  const { result } = renderHook(() => useCanvasLayout(7, resultAt(3), reload));

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));
  expect(
    JSON.parse(fetchMock.callHistory.calls()[1].options.body as string),
  ).toEqual({
    base_revision: 3,
    ops: [{ op: 'place', id: 'kpi', layout: MOVED }],
  });
  await waitFor(() => expect(result.current.saving).toBe(false));
  expect(result.current.placements.kpi).toEqual(MOVED);
});

test('the undone notice survives a gesture queued behind the refetch', async () => {
  fetchMock.patch(endpoint, 409, { repeat: 1 });
  fetchMock.patch(endpoint, {
    result: { revision: 5, ops: [], placements: { trend: SETTLED } },
  });
  const reload = jest.fn();
  const { result, rerender } = renderHook(
    ({ placements }: { placements: Record<string, GridPlacement> }) =>
      useCanvasLayout(
        7,
        resultAt(placements.kpi ? 3 : 4, true, placements),
        reload,
      ),
    { initialProps: { placements: { kpi: KPI, trend: TREND } } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(reload).toHaveBeenCalled());
  // Dropped while the refetch is out: held behind the retry.
  act(() => result.current.place('trend', QUEUED));
  // The refetch no longer has the widget the first gesture moved.
  rerender({ placements: { trend: TREND } });

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));
  expect(
    JSON.parse(fetchMock.callHistory.calls()[1].options.body as string),
  ).toEqual({
    base_revision: 4,
    ops: [{ op: 'place', id: 'trend', layout: QUEUED }],
  });
  // Said once the replay went out, not wiped by it.
  expect(result.current.error).toContain('changed while you were editing');
});

test('a rejected write names the placement its issue points at', async () => {
  fetchMock.patch(endpoint, {
    status: 422,
    body: {
      message: 'The operations produce an invalid definition',
      errors: [{ path: '/nodes/kpi/layout', message: 'colSpan 30 exceeds' }],
      operation: 0,
    },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() => expect(result.current.error).toBe('colSpan 30 exceeds'));
  expect(result.current.errorAt).toBe('kpi');
});

test('a refused write names permission as the reason', async () => {
  fetchMock.patch(endpoint, 403);
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() =>
    expect(result.current.error).toContain('do not have permission'),
  );
});

test('a user without edit permission writes nothing', () => {
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3, false), jest.fn()),
  );

  act(() => result.current.place('kpi', MOVED));

  expect(fetchMock.callHistory.calls()).toHaveLength(0);
  expect(result.current.placements.kpi).toEqual(KPI);
});

test('a second drag is based on the revision the first write returned', async () => {
  // The regression this guards: basing every write on the definition's
  // revision, which only advances when a realtime nudge triggers a refetch.
  // Without one, the second drag collided with the user's own first drag.
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));

  const again: GridPlacement = { col: 13, row: 1, colSpan: 6, rowSpan: 4 };
  act(() => result.current.place('kpi', again));
  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));

  const bases = fetchMock.callHistory
    .calls()
    .map(call => JSON.parse(call.options.body as string).base_revision);
  // 3 is the loaded definition; 4 is what the first write returned.
  expect(bases).toEqual([3, 4]);
});

test('drags made while a write is in flight are coalesced, not conflicted', async () => {
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  const second: GridPlacement = { col: 13, row: 1, colSpan: 6, rowSpan: 4 };
  const third: GridPlacement = { col: 19, row: 1, colSpan: 6, rowSpan: 4 };
  act(() => {
    // Three gestures before the first response can land.
    result.current.place('kpi', MOVED);
    result.current.place('kpi', second);
    result.current.place('trend', third);
  });

  // The last intent per node is shown straight away.
  expect(result.current.placements.kpi).toEqual(second);
  expect(result.current.placements.trend).toEqual(third);

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));
  const [first, follow] = fetchMock.callHistory
    .calls()
    .map(call => JSON.parse(call.options.body as string));
  expect(first.ops).toEqual([{ op: 'place', id: 'kpi', layout: MOVED }]);
  // The queued gestures go out together, on the confirmed revision.
  expect(follow.base_revision).toBe(4);
  expect(follow.ops).toEqual([
    { op: 'place', id: 'kpi', layout: second },
    { op: 'place', id: 'trend', layout: third },
  ]);
  expect(result.current.error).toBeUndefined();
});

test('a node moved twice while a write is in flight is sent last', async () => {
  // The queue goes out as ordered `place` ops and the server lets a later op
  // win a contested cell. `Map.set` on a key the map already holds keeps that
  // key's original position, so without deleting first the newest gesture
  // would be applied before a sibling it was dropped on top of and lose.
  let release: () => void = () => {};
  const held = new Promise<Response>(resolve => {
    release = () =>
      resolve(
        new Response(
          JSON.stringify({
            result: {
              revision: 4,
              ops: [],
              placements: { kpi: MOVED, trend: TREND },
              layouts: { kpi: MOVED, trend: TREND },
            },
          }),
          { headers: { 'Content-Type': 'application/json' } },
        ),
      );
  });
  fetchMock.patch(endpoint, () => held, { repeat: 1 });
  fetchMock.patch(endpoint, {
    result: {
      revision: 5,
      ops: [],
      placements: { kpi: MOVED, trend: TREND },
      layouts: { kpi: MOVED, trend: TREND },
    },
  });

  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  const second: GridPlacement = { col: 1, row: 2, colSpan: 6, rowSpan: 4 };
  const third: GridPlacement = { col: 1, row: 3, colSpan: 24, rowSpan: 8 };
  const last: GridPlacement = { col: 1, row: 3, colSpan: 6, rowSpan: 4 };

  act(() => {
    // The first write goes out and is held open.
    result.current.place('kpi', MOVED);
    // These three queue behind it: kpi, then trend, then kpi again.
    result.current.place('kpi', second);
    result.current.place('trend', third);
    result.current.place('kpi', last);
  });

  release();

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));
  const followUp = JSON.parse(
    fetchMock.callHistory.calls()[1].options.body as string,
  );

  // kpi was dropped last, so it must be applied last.
  expect(followUp.ops).toEqual([
    { op: 'place', id: 'trend', layout: third },
    { op: 'place', id: 'kpi', layout: last },
  ]);
});

test('a gesture queued behind a write is not undone by that write landing', async () => {
  // The first write resolves; the follow-up is held open so the window
  // between them is observable. Inside it the queued gesture must still show.
  let releaseFollowUp: () => void = () => {};
  const followUp = new Promise<Response>(resolve => {
    releaseFollowUp = () =>
      resolve(
        new Response(
          JSON.stringify({
            result: {
              revision: 5,
              ops: [],
              // The server pushed trend down to fit, so this differs from the
              // optimistic QUEUED: the assertions below can only pass if the
              // follow-up's response was actually consumed.
              placements: { kpi: MOVED, trend: SETTLED },
            },
          }),
          { headers: { 'Content-Type': 'application/json' } },
        ),
      );
  });
  fetchMock
    .patch(
      endpoint,
      {
        result: {
          revision: 4,
          ops: [],
          placements: { kpi: MOVED, trend: TREND },
        },
      },
      { repeat: 1 },
    )
    .patch(endpoint, () => followUp);

  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => {
    result.current.place('kpi', MOVED);
    // Queued: the first request is already in flight.
    result.current.place('trend', QUEUED);
  });

  // Both requests have gone out, so the first one's response has landed.
  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));

  // The regression: the first response's placements have trend at TREND, and
  // overwriting with them would snap the widget back mid-flight.
  expect(result.current.placements.trend).toEqual(QUEUED);
  expect(result.current.placements.kpi).toEqual(MOVED);

  // Not yet acknowledged, so the revision is still the first write's.
  expect(result.current.revision).toBe(4);

  releaseFollowUp();

  // The follow-up's acknowledgement is consumed: its own placement for trend
  // replaces the optimistic one, and its revision becomes the base the next
  // write will use. Leaving `confirmed` stale here is what made later writes
  // conflict, so the revision is the real assertion.
  await waitFor(() => expect(result.current.revision).toBe(5));
  expect(result.current.placements.trend).toEqual(SETTLED);
  expect(result.current.placements.kpi).toEqual(MOVED);
});

test('a swap queued behind a write holds both widgets when that write lands', async () => {
  let releaseFollowUp: () => void = () => {};
  const followUp = new Promise<Response>(resolve => {
    releaseFollowUp = () =>
      resolve(
        new Response(
          JSON.stringify({
            result: {
              revision: 5,
              ops: [],
              placements: { kpi: TREND, trend: MOVED },
            },
          }),
          { headers: { 'Content-Type': 'application/json' } },
        ),
      );
  });
  fetchMock
    .patch(
      endpoint,
      {
        result: {
          revision: 4,
          ops: [],
          placements: { kpi: MOVED, trend: TREND },
        },
      },
      { repeat: 1 },
    )
    .patch(endpoint, () => followUp);

  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => {
    result.current.place('kpi', MOVED);
    // Queued behind the place: 'kpi' takes the trend's slot and 'trend'
    // takes the one 'kpi' was dropped on.
    result.current.swap('kpi', TREND, 'trend', MOVED);
  });

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));

  // The first response has 'trend' at TREND; the partner must not snap back.
  expect(result.current.placements.kpi).toEqual(TREND);
  expect(result.current.placements.trend).toEqual(MOVED);

  releaseFollowUp();
  await waitFor(() => expect(result.current.revision).toBe(5));
});

test('with a draft open, the write goes to the draft and not the canvas', async () => {
  const draftEndpoint = 'glob:*/api/v1/canvas/draft';
  fetchMock.patch(draftEndpoint, {
    result: { revision: 1, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const { result } = renderHook(() =>
    // A draft counts its own revisions, starting at 0.
    useCanvasLayout(7, resultAt(0), jest.fn(), 'tok-123'),
  );

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));
  const [call] = fetchMock.callHistory.calls();
  expect(call.url).toContain('/api/v1/canvas/draft');
  expect(call.url).not.toContain('/definition');
  expect(
    (call.options.headers as Record<string, string>)['x-canvas-draft'],
  ).toBe('tok-123');
  // The draft route takes `revision`, not `base_revision`.
  expect(JSON.parse(call.options.body as string)).toEqual({
    revision: 0,
    ops: [{ op: 'place', id: 'kpi', layout: MOVED }],
  });
});

test('switching surface drops the revision confirmed on the other one', async () => {
  fetchMock.patch(endpoint, {
    result: { revision: 29, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  fetchMock.patch('glob:*/api/v1/canvas/draft', {
    result: { revision: 1, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const { result, rerender } = renderHook(
    ({ token, revision }: { token?: string; revision: number }) =>
      useCanvasLayout(7, resultAt(revision), jest.fn(), token),
    { initialProps: { token: undefined as string | undefined, revision: 28 } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));

  // Opening a draft: revision 29 confirmed on the canvas must not become the
  // base of a draft write, which would be a revision the draft never had.
  rerender({ token: 'tok-123', revision: 0 });
  act(() => result.current.place('kpi', MOVED));

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));
  const [, draftCall] = fetchMock.callHistory.calls();
  expect(JSON.parse(draftCall.options.body as string).revision).toBe(0);
});

test('a write still in flight when the surface changes is dropped', async () => {
  // The test above switches surface only after the canvas write has returned.
  // A pending one still returns, and consuming it would put revision 29 into
  // `confirmed` for a draft that counts from zero -- so the draft's next
  // write would be based on a revision it never had. It would also clear
  // `writing`, letting a second draft write go out alongside the first.
  let answerCanvas: () => void = () => {};
  const canvasResponse = new Promise<Response>(resolve => {
    answerCanvas = () =>
      resolve(
        new Response(
          JSON.stringify({
            result: {
              revision: 29,
              ops: [],
              placements: { kpi: MOVED, trend: TREND },
              layouts: { kpi: MOVED, trend: TREND },
            },
          }),
          { headers: { 'Content-Type': 'application/json' } },
        ),
      );
  });
  fetchMock.patch(endpoint, () => canvasResponse);
  fetchMock.patch('glob:*/api/v1/canvas/draft', {
    result: {
      revision: 1,
      ops: [],
      placements: { kpi: MOVED, trend: TREND },
      layouts: { kpi: MOVED, trend: TREND },
    },
  });

  const { result, rerender } = renderHook(
    ({ token, revision }: { token?: string; revision: number }) =>
      useCanvasLayout(7, resultAt(revision), jest.fn(), token),
    { initialProps: { token: undefined as string | undefined, revision: 28 } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));

  // The plan opens while that write is still open, and only then does the
  // canvas answer.
  rerender({ token: 'tok-123', revision: 0 });
  await act(async () => {
    answerCanvas();
  });

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));
  const [, draftCall] = fetchMock.callHistory.calls();
  expect(JSON.parse(draftCall.options.body as string).revision).toBe(0);
  // And the stale revision never surfaced as the draft's own.
  expect(result.current.revision).toBe(1);
});

test("a write's stored layouts replace the fetched ones", async () => {
  // The server resolves placement from stored layouts and writes a pushed
  // node's new row back into its own, so after one drop the fetched layouts
  // are behind. A drag preview resolving from them would disagree with the
  // write that follows it.
  const pushedLayout = { col: 1, row: 9, colSpan: 24, rowSpan: 8 };
  fetchMock.patch(endpoint, {
    result: {
      revision: 4,
      ops: [],
      placements: { kpi: MOVED, trend: pushedLayout },
      layouts: { kpi: MOVED, trend: pushedLayout },
    },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  expect(result.current.layouts).toEqual({ kpi: KPI, trend: TREND });

  act(() => result.current.place('kpi', MOVED));

  // The moved node's layout is known at once: the op sends this placement as
  // its layout, so that is what the server will store.
  expect(result.current.layouts.kpi).toEqual(MOVED);

  await waitFor(() =>
    expect(result.current.layouts.trend).toEqual(pushedLayout),
  );
});

test("a write's child order replaces the fetched one", async () => {
  // `place` reorders the parent's children server-side so the dropped widget
  // keeps the spot it landed on. A preview resolving against the fetched order
  // would put the neighbours somewhere the server does not, and they would
  // jump on release.
  fetchMock.patch(endpoint, {
    result: {
      revision: 4,
      ops: [],
      placements: { kpi: MOVED, trend: TREND },
      layouts: { kpi: MOVED, trend: TREND },
      // The drop landed on `trend`, so `kpi` now comes first.
      childOrder: { root: ['kpi', 'trend'] },
    },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  expect(result.current.childOrder).toEqual({ root: ['trend', 'kpi'] });

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() =>
    expect(result.current.childOrder).toEqual({ root: ['kpi', 'trend'] }),
  );
});

test("a write's span limits replace the fetched ones", async () => {
  // A container's row minimum is the rows its children occupy, so a write
  // that moves a child moves the minimum. Clamping to the fetched limits
  // would let the user shrink a container past a minimum the server has
  // already raised, and the server would restore the span at the new row.
  fetchMock.patch(endpoint, {
    result: {
      revision: 4,
      ops: [],
      placements: { kpi: MOVED, trend: TREND },
      layouts: { kpi: MOVED, trend: TREND },
      childOrder: { root: ['kpi', 'trend'] },
      layoutConstraints: { kpi: { minRowSpan: 8 } },
    },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  expect(result.current.layoutConstraints).toEqual({ kpi: { minRowSpan: 4 } });

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() =>
    expect(result.current.layoutConstraints).toEqual({
      kpi: { minRowSpan: 8 },
    }),
  );
});

test('a gesture queued behind a failing write is dropped with it', async () => {
  // The queue is cleared on failure. Without that, `finally` would send the
  // queued drop on top of a layout the user has just been told was undone --
  // a second request, based on a revision the first write never reached.
  let fail: () => void = () => {};
  const held = new Promise<Response>(resolve => {
    fail = () =>
      resolve(
        new Response(JSON.stringify({ message: 'no' }), {
          status: 422,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
  });
  fetchMock.patch(endpoint, () => held);

  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => {
    result.current.place('kpi', MOVED);
    // Queued: the first request is still open.
    result.current.place('trend', QUEUED);
  });

  expect(result.current.placements.trend).toEqual(QUEUED);

  await act(async () => {
    fail();
  });

  // Only the first request went out; the queued one was dropped with it.
  await waitFor(() => expect(result.current.error).toBeDefined());
  expect(fetchMock.callHistory.calls()).toHaveLength(1);
  // Both gestures are off the screen, not just the one that failed.
  expect(result.current.placements.trend).toEqual(TREND);
  expect(result.current.placements.kpi).toEqual(KPI);
  // And nothing is still believed to be in flight.
  expect(result.current.saving).toBe(false);
});

test('a widget leaving its container is sent as a move, not a place', async () => {
  // `place` only changes a layout within the container a widget already
  // lives in, so it cannot say that the widget now lives somewhere else.
  fetchMock.patch(endpoint, {
    result: {
      revision: 4,
      ops: [],
      placements: { kpi: MOVED, trend: TREND },
      layouts: { kpi: MOVED, trend: TREND },
      childOrder: { root: ['kpi', 'trend'] },
      layoutConstraints: {},
    },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.move('kpi', 'group-1', 2, MOVED));

  // Shown in its new home straight away, as a drag within a grid is.
  expect(result.current.placements.kpi).toEqual(MOVED);

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));
  const body = JSON.parse(
    fetchMock.callHistory.calls()[0].options.body as string,
  );
  expect(body.ops).toEqual([
    { op: 'move', id: 'kpi', parent: 'group-1', index: 2, layout: MOVED },
  ]);
});

test('an exchange of places goes out as one operation', async () => {
  // Not two `place`s. The grid is resolved after every operation, so the
  // second would be decided against the grid the first left behind -- which
  // is not the grid either widget was chosen against, and not what the drag
  // showed. The server exchanges them in one step instead.
  fetchMock.patch(endpoint, {
    result: {
      revision: 4,
      ops: [],
      placements: { kpi: TREND, trend: KPI },
      layouts: { kpi: TREND, trend: KPI },
      childOrder: { root: ['trend', 'kpi'] },
      layoutConstraints: {},
    },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.swap('kpi', TREND, 'trend', KPI));

  // Both shown in their new places at once.
  expect(result.current.placements.kpi).toEqual(TREND);
  expect(result.current.placements.trend).toEqual(KPI);

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));
  const body = JSON.parse(
    fetchMock.callHistory.calls()[0].options.body as string,
  );
  expect(body.ops).toEqual([{ op: 'swap', id: 'kpi', partner: 'trend' }]);
});

test('the reported revision follows the writes, so a commit can use it', async () => {
  // The regression this guards: publishing a draft sends the revision the
  // definition was fetched at. A drag moves the draft on immediately, so a
  // commit right after a drag was rejected until the next poll caught up.
  fetchMock.patch('glob:*/api/v1/canvas/draft', {
    result: { revision: 1, ops: [], placements: { kpi: MOVED, trend: TREND } },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(0), jest.fn(), 'tok-123'),
  );

  // A freshly opened draft is at the revision it was fetched at.
  expect(result.current.revision).toBe(0);

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() => expect(result.current.revision).toBe(1));
});

test('the reported revision is never an optimistic guess', () => {
  // Nothing has been confirmed, so a write in flight must not advance it:
  // a commit naming a revision the server has not reached is rejected too.
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(4), jest.fn()),
  );

  act(() => result.current.place('kpi', MOVED));

  expect(result.current.revision).toBe(4);
});

test('saving is set while a write is in flight and clears once the queue drains', async () => {
  // Guards the race a reviewer found: Publish stays clickable during a write,
  // commits the older revision, deletes the draft, and the move is lost.
  let releaseFirst: () => void = () => {};
  const held = new Promise<Response>(resolve => {
    releaseFirst = () =>
      resolve(
        new Response(
          JSON.stringify({
            result: { revision: 4, ops: [], placements: { kpi: MOVED } },
          }),
          { headers: { 'Content-Type': 'application/json' } },
        ),
      );
  });
  fetchMock
    .patch(endpoint, () => held, { repeat: 1 })
    .patch(endpoint, {
      result: { revision: 5, ops: [], placements: { kpi: MOVED } },
    });

  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  expect(result.current.saving).toBe(false);

  act(() => {
    result.current.place('kpi', MOVED);
    // Queued behind the first, so saving must stay set across both.
    result.current.place('trend', QUEUED);
  });
  expect(result.current.saving).toBe(true);

  releaseFirst();

  // Only false once the queued follow-up has landed too.
  await waitFor(() => expect(result.current.saving).toBe(false));
  expect(fetchMock.callHistory.calls()).toHaveLength(2);
  expect(result.current.revision).toBe(5);
});

test('saving clears after a failed write, so publishing is not blocked forever', async () => {
  fetchMock.patch(endpoint, 422);
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() => expect(result.current.saving).toBe(false));
  expect(result.current.error).toBeDefined();
});

test('a failed write keeps the layout the server already acknowledged', async () => {
  // The regression this guards: falling back to the fetched definition, which
  // is behind every acknowledged drag, so an earlier accepted move vanished
  // from the screen until the next poll even though the server had it.
  const pushed: GridPlacement = { col: 1, row: 9, colSpan: 24, rowSpan: 8 };
  fetchMock
    .patch(
      endpoint,
      {
        result: {
          revision: 4,
          ops: [],
          placements: { kpi: MOVED, trend: pushed },
        },
      },
      { repeat: 1 },
    )
    .patch(endpoint, 422);
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  // First drag is accepted; the server also pushed the trend down.
  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(result.current.revision).toBe(4));

  // Second drag is rejected.
  const again: GridPlacement = { col: 13, row: 1, colSpan: 6, rowSpan: 4 };
  act(() => result.current.place('kpi', again));
  await waitFor(() => expect(result.current.error).toBeDefined());

  // The rejected drag is undone, but the accepted one survives -- both the
  // widget that moved and the sibling the server pushed.
  expect(result.current.placements.kpi).toEqual(MOVED);
  expect(result.current.placements.trend).toEqual(pushed);
  expect(result.current.revision).toBe(4);
});

test('the scopes a write resolves arrive with it', async () => {
  // A scope follows the tree: a widget reparented by a drag is driven by its
  // new container's filters. Reading them from the fetched definition instead
  // leaves it querying with the old container's filter until a refetch --
  // and with polling off there is none.
  fetchMock.patch(endpoint, {
    result: {
      revision: 4,
      ops: [],
      placements: { kpi: MOVED, trend: TREND },
      filterScopes: { f: ['kpi', 'trend'] },
      crossFilterScopes: { trend: ['kpi'] },
      customizationScopes: {},
      eventScopes: { f: ['kpi', 'trend'] },
    },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  expect(result.current.filterScopes).toEqual({ f: ['kpi'] });

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() =>
    expect(result.current.filterScopes).toEqual({ f: ['kpi', 'trend'] }),
  );
  expect(result.current.crossFilterScopes).toEqual({ trend: ['kpi'] });
  // Events too. They were the one kind left reading the fetched definition,
  // so a widget dragged into a group went on listening to the group it came
  // from -- the wiring that is hardest to notice is wrong, because nothing
  // shows until something is published.
  expect(result.current.eventScopes).toEqual({ f: ['kpi', 'trend'] });
});

test('what the draft holds arrives with the write, not with the next poll', async () => {
  // The banner tags each widget with what was last done to it, and offers
  // Save once the draft holds something. Both were read off the fetched
  // definition, which does not catch up until the next poll -- five seconds
  // by default. So a widget wore the tag of the change before this one for
  // several seconds after being resized, and Save stayed dark for the same
  // stretch after the first change of a session.
  fetchMock.patch(endpoint, {
    result: {
      revision: 4,
      ops: [],
      placements: { kpi: MOVED, trend: TREND },
      changes: [{ kind: 'resized', nodeId: 'kpi', by: 'user' }],
      empty: false,
    },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  expect(result.current.changes).toBeUndefined();

  act(() => result.current.place('kpi', MOVED));

  await waitFor(() =>
    expect(result.current.changes).toEqual([
      { kind: 'resized', nodeId: 'kpi', by: 'user' },
    ]),
  );
  expect(result.current.empty).toBe(false);
});

test('and gives way once a fetch has gone past it', async () => {
  // The other half of the same staleness. A draft can move on without this
  // client writing anything -- an undo reloads it, and the assistant edits
  // the same draft -- so what the last write said has to stop being the
  // answer as soon as the definition is further along than it.
  fetchMock.patch(endpoint, {
    result: {
      revision: 4,
      ops: [],
      placements: { kpi: MOVED, trend: TREND },
      changes: [{ kind: 'resized', nodeId: 'kpi', by: 'user' }],
      empty: false,
    },
  });
  const { result, rerender } = renderHook(
    ({ fetched }: { fetched: CanvasDefinitionResult }) =>
      useCanvasLayout(7, fetched, jest.fn()),
    { initialProps: { fetched: resultAt(3) } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(result.current.changes).toHaveLength(1));

  // A later definition arrives, carrying a draft that has moved on.
  rerender({
    fetched: {
      ...resultAt(6),
      changes: [{ kind: 'removed', nodeId: 'trend', by: 'ai' }],
      empty: false,
    } as unknown as CanvasDefinitionResult,
  });

  expect(result.current.changes).toEqual([
    { kind: 'removed', nodeId: 'trend', by: 'ai' },
  ]);
});

test('a new draft does not open holding the last one', async () => {
  // A draft counts its revisions from its own zero, so whatever the previous
  // one reached is the greater number and would win every comparison. Left
  // behind, a fresh draft opened showing the changes of the one before it,
  // and Save lit up over a draft that held nothing.
  fetchMock.patch('glob:*/api/v1/canvas/draft', {
    result: {
      revision: 11,
      ops: [],
      placements: { kpi: MOVED, trend: TREND },
      changes: [{ kind: 'moved', nodeId: 'kpi', by: 'user' }],
      empty: false,
    },
  });
  const { result, rerender } = renderHook(
    ({ token }: { token: string }) =>
      useCanvasLayout(7, resultAt(10), jest.fn(), token),
    { initialProps: { token: 'first-draft' } },
  );

  act(() => result.current.place('kpi', MOVED));
  await waitFor(() => expect(result.current.changes).toHaveLength(1));

  rerender({ token: 'second-draft' });

  expect(result.current.changes).toBeUndefined();
  expect(result.current.empty).toBeUndefined();
});

test('a widget carried to another grid belongs to it at once', () => {
  // Where it goes is not in doubt -- the gesture named the container and the
  // place in it, and `move` puts it exactly there. Waiting for the response
  // left the widget a child of the grid it came from while already wearing
  // the placement of the grid it was going to; those are in different column
  // units, so for a round trip it was drawn somewhere neither grid had put
  // it, and then jumped.
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: {} },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  expect(result.current.childOrder).toEqual({ root: ['trend', 'kpi'] });

  act(() =>
    result.current.move('kpi', 'g', 0, {
      col: 1,
      row: 1,
      colSpan: 6,
      rowSpan: 2,
    }),
  );

  expect(result.current.childOrder).toEqual({ root: ['trend'], g: ['kpi'] });
});

test("a widget carried into a row of another grid shows at that row's height", () => {
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: {} },
  });
  const TALL: GridPlacement = { col: 1, row: 1, colSpan: 6, rowSpan: 8 };
  const { result } = renderHook(() =>
    useCanvasLayout(
      7,
      {
        ...resultAt(3, true, { kpi: KPI, trend: TREND, tall: TALL }),
        layouts: { kpi: KPI, trend: TREND, tall: TALL },
        childOrder: { root: ['trend', 'kpi'], g: ['tall'] },
        gridColumns: { g: 24 },
      } as unknown as CanvasDefinitionResult,
      jest.fn(),
    ),
  );

  act(() => result.current.move('kpi', 'g', 1, MOVED));

  // Not its old height until the response lands: the server grows it too.
  expect(result.current.placements.kpi).toEqual({ ...MOVED, rowSpan: 8 });
  expect(result.current.layouts.kpi).toEqual({ ...MOVED, rowSpan: 8 });
});

test('a drop within one grid is ordered as its placements were settled', () => {
  // The placements below are settled from a replay that reorders the drop,
  // so the order has to follow: anything re-derived from it before the
  // response lands would otherwise put the drop back in its old position.
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: {} },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  expect(result.current.childOrder).toEqual({ root: ['trend', 'kpi'] });

  // Above 'trend', so ahead of it in reading order.
  act(() => result.current.place('kpi', MOVED));

  expect(result.current.childOrder).toEqual({ root: ['kpi', 'trend'] });
});

test('a drop that reorders nothing keeps the order as it was', () => {
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: {} },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  const before = result.current.childOrder;

  // Below 'trend', where it already is in reading order.
  act(() =>
    result.current.place('kpi', { col: 1, row: 20, colSpan: 6, rowSpan: 4 }),
  );

  // The very same object, not an equal one: rebuilding it on a write that
  // reorders nothing would hand every grid a fresh map to re-render for.
  expect(result.current.childOrder).toBe(before);
});

test('a failed removal puts the widget back', async () => {
  fetchMock.patch(endpoint, 422);
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.remove('kpi'));
  expect(result.current.removed.has('kpi')).toBe(true);

  await waitFor(() => expect(result.current.error).toBeDefined());
  expect(result.current.removed.has('kpi')).toBe(false);
});

test('a removal undone before a fetch saw it gone shows the widget again', async () => {
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: { trend: TREND } },
  });
  const { result, rerender } = renderHook(
    ({ revision }: { revision: number }) =>
      useCanvasLayout(7, resultAt(revision), jest.fn()),
    { initialProps: { revision: 3 } },
  );

  act(() => result.current.remove('kpi'));
  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));
  await waitFor(() => expect(result.current.saving).toBe(false));
  expect(result.current.removed.has('kpi')).toBe(true);

  // Undone: the next fetch is past the removal and still holds the widget.
  rerender({ revision: 5 });

  expect(result.current.removed.has('kpi')).toBe(false);
});

test('switching surface brings back a widget removed on the other one', async () => {
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: { trend: TREND } },
  });
  const { result, rerender } = renderHook(
    ({ token, revision }: { token?: string; revision: number }) =>
      useCanvasLayout(7, resultAt(revision), jest.fn(), token),
    { initialProps: { token: undefined as string | undefined, revision: 3 } },
  );

  act(() => result.current.remove('kpi'));
  await waitFor(() => expect(result.current.saving).toBe(false));
  expect(result.current.removed.has('kpi')).toBe(true);

  // A draft counts from zero, so its revision never passes the one the
  // removal was confirmed at: only the reset clears it.
  rerender({ token: 'tok-123', revision: 0 });

  expect(result.current.removed.has('kpi')).toBe(false);
});

test('a drop the settle pushes off its cell shows where it settled', () => {
  fetchMock.patch(endpoint, new Promise(() => {}));
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  // Onto the lower half of 'trend', which orders it after 'trend' and so
  // pushes it below rather than pushing 'trend' aside.
  act(() =>
    result.current.place('kpi', { col: 1, row: 10, colSpan: 6, rowSpan: 4 }),
  );

  expect(result.current.placements.trend).toEqual(TREND);
  expect(result.current.placements.kpi).toEqual({
    col: 1,
    row: 13,
    colSpan: 6,
    rowSpan: 4,
  });
});

test('a grid added after the first render is still settled locally', () => {
  // Stable, so `write` keeps its identity across the refetch below and would
  // read a stale definition if it closed over one.
  const reload = jest.fn();
  fetchMock.patch(endpoint, {
    result: { revision: 5, ops: [], placements: {} },
  });
  const A: GridPlacement = { col: 1, row: 1, colSpan: 24, rowSpan: 2 };
  const B: GridPlacement = { col: 1, row: 3, colSpan: 24, rowSpan: 2 };
  const withGroup = {
    ...resultAt(4),
    placements: { kpi: KPI, trend: TREND, a: A, b: B },
    layouts: { kpi: KPI, trend: TREND, a: A, b: B },
    childOrder: { root: ['trend', 'kpi'], g: ['a', 'b'] },
    gridColumns: { g: 24 },
  } as CanvasDefinitionResult;
  const { result, rerender } = renderHook(
    ({ source }: { source: CanvasDefinitionResult }) =>
      useCanvasLayout(7, source, reload),
    { initialProps: { source: resultAt(3) } },
  );

  rerender({ source: withGroup });
  // Dropped onto 'b', which is pushed down out of its way.
  act(() => result.current.place('a', B));

  expect(result.current.placements.b).toEqual({
    col: 1,
    row: 5,
    colSpan: 24,
    rowSpan: 2,
  });
});

test('the widgets a drop pushes aside hold where they were pushed to', () => {
  // The one that moved is sent as its own layout, so the server stores
  // exactly that. The ones it shoves are the server's to place, and their new
  // positions only arrive with the response -- so they snapped back to where
  // they had started for a round trip, having just been watched moving aside
  // under the pointer.
  fetchMock.patch(endpoint, {
    result: { revision: 4, ops: [], placements: {} },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  expect(result.current.placements.kpi).toEqual(KPI);

  // 'trend' dropped onto 'kpi' at the top takes the spot and pushes it down.
  act(() => result.current.place('trend', { ...TREND, row: 1 }));

  expect(result.current.placements.trend).toEqual({ ...TREND, row: 1 });
  expect(result.current.placements.kpi).toEqual({ ...KPI, row: 9 });
  // Its stored layout is left alone, though: what gets written for a pushed
  // widget is the server's to say, and an auto-placed one has no column of
  // its own to be given one here.
  expect(result.current.layouts.kpi).toEqual(KPI);
});

test('tidy is sent as one tidy op, and the response settles the layout', async () => {
  const tidied: GridPlacement = { col: 1, row: 1, colSpan: 24, rowSpan: 8 };
  fetchMock.patch(endpoint, {
    result: {
      revision: 4,
      ops: [{ op: 'tidy' }],
      placements: { kpi: KPI, trend: { ...tidied, row: 5 } },
      layouts: { kpi: KPI, trend: { ...tidied, row: 5 } },
      childOrder: { root: ['kpi', 'trend'] },
      layoutConstraints: {},
    },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3), jest.fn()),
  );

  act(() => result.current.tidy());

  // Not optimistic: nothing moves until the server says where.
  expect(result.current.placements).toEqual({ kpi: KPI, trend: TREND });
  expect(result.current.saving).toBe(true);

  await waitFor(() => expect(result.current.saving).toBe(false));
  const [call] = fetchMock.callHistory.calls();
  expect(JSON.parse(call.options.body as string)).toEqual({
    base_revision: 3,
    ops: [{ op: 'tidy' }],
  });
  expect(result.current.revision).toBe(4);
  expect(result.current.childOrder).toEqual({ root: ['kpi', 'trend'] });
});

test('tidy goes to the draft while one is open', async () => {
  fetchMock.patch('glob:*/api/v1/canvas/draft', {
    result: { revision: 1, ops: [{ op: 'tidy' }], placements: {} },
  });
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(0), jest.fn(), 'tok-123'),
  );

  act(() => result.current.tidy());

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));
  const [call] = fetchMock.callHistory.calls();
  expect(call.url).toContain('/api/v1/canvas/draft');
  expect(JSON.parse(call.options.body as string)).toEqual({
    revision: 0,
    ops: [{ op: 'tidy' }],
  });
});

test('tidy does nothing for someone who cannot edit', () => {
  const { result } = renderHook(() =>
    useCanvasLayout(7, resultAt(3, false), jest.fn()),
  );

  act(() => result.current.tidy());

  expect(fetchMock.callHistory.calls()).toHaveLength(0);
});

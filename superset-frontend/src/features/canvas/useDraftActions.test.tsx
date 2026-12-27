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
import fetchMock from 'fetch-mock';
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import { useDraftActions } from './useDraftActions';

const mockToasts = { addDangerToast: jest.fn(), addSuccessToast: jest.fn() };
jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: (Component: unknown) => Component,
  useToasts: () => mockToasts,
}));

const commitEndpoint = 'glob:*/api/v1/canvas/draft/commit';
const draftEndpoint = 'glob:*/api/v1/canvas/draft';

beforeEach(() => {
  jest.clearAllMocks();
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

function Harness({
  onClosed,
  onBusyChange,
  onCanvasChanged,
}: {
  onClosed: () => void;
  onBusyChange?: (busy: boolean) => void;
  onCanvasChanged?: () => Promise<unknown> | void;
}) {
  const actions = useDraftActions(
    'tok-123',
    4,
    onClosed,
    onBusyChange,
    undefined,
    onCanvasChanged,
  );
  return (
    <>
      <button type="button" onClick={actions.publish}>
        Publish
      </button>
      <button type="button" onClick={actions.discard}>
        Discard
      </button>
      <span>{actions.busy ? 'busy' : 'free'}</span>
    </>
  );
}

const renderHarness = (onBusyChange?: (busy: boolean) => void) => {
  const onClosed = jest.fn();
  render(<Harness onClosed={onClosed} onBusyChange={onBusyChange} />, {
    useRedux: true,
  });
  return onClosed;
};

const click = (name: string) =>
  fireEvent.click(screen.getByRole('button', { name }));

test('publishing commits the draft at the revision it was given', async () => {
  fetchMock.post(commitEndpoint, { result: { revision: 5 } });
  const onClosed = renderHarness();

  click('Publish');

  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));
  const [call] = fetchMock.callHistory.calls();
  expect(JSON.parse(call.options.body as string)).toEqual({ revision: 4 });
  expect(
    (call.options.headers as Record<string, string>)['x-canvas-draft'],
  ).toBe('tok-123');
  await waitFor(() => expect(onClosed).toHaveBeenCalled());
});

test('discarding deletes the draft', async () => {
  fetchMock.delete(draftEndpoint, { result: 'deleted' });
  const onClosed = renderHarness();

  click('Discard');

  // The request itself, not just the close: the draft closes after any
  // resolved action, so asserting only `onClosed` passes even when nothing is
  // sent and the draft survives.
  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(1));
  const [call] = fetchMock.callHistory.calls();
  expect(call.options.method?.toUpperCase()).toBe('DELETE');
  expect(call.url).toContain('/api/v1/canvas/draft');
  expect(
    (call.options.headers as Record<string, string>)['x-canvas-draft'],
  ).toBe('tok-123');
  await waitFor(() => expect(onClosed).toHaveBeenCalled());
});

test('busy is reported for the whole commit, so edits can be stopped', async () => {
  // Guards the race: a commit reads a revision then deletes the draft, so a
  // change accepted in between is replayed by nothing and silently lost.
  let finishCommit: () => void = () => {};
  const held = new Promise<Response>(resolve => {
    finishCommit = () =>
      resolve(
        new Response(JSON.stringify({ result: { revision: 5 } }), {
          headers: { 'Content-Type': 'application/json' },
        }),
      );
  });
  fetchMock.post(commitEndpoint, () => held);
  const onBusyChange = jest.fn();
  renderHarness(onBusyChange);

  click('Publish');

  // Busy before the request settles, which is the window the race lives in.
  await waitFor(() => expect(onBusyChange).toHaveBeenCalledWith(true));
  expect(onBusyChange).not.toHaveBeenCalledWith(false);
  expect(screen.getByText('busy')).toBeInTheDocument();

  finishCommit();

  await waitFor(() => expect(onBusyChange).toHaveBeenCalledWith(false));
});

test('busy is reported false again when a commit fails', async () => {
  fetchMock.post(commitEndpoint, 409);
  const onBusyChange = jest.fn();
  const onClosed = renderHarness(onBusyChange);

  click('Publish');

  // Otherwise a rejected publish would leave the canvas uneditable.
  await waitFor(() => expect(onBusyChange).toHaveBeenCalledWith(false));
  // And the draft stays open: its changes are still only in the draft.
  expect(onClosed).not.toHaveBeenCalled();
});

test('a publish refused because the canvas moved on hands the draft to a rebase', async () => {
  fetchMock.post(commitEndpoint, {
    status: 409,
    body: {
      message: 'The canvas changed since this draft started',
      canvasChanged: true,
      error_type: 'CanvasRevisionConflict',
    },
  });
  const onClosed = jest.fn();
  const onCanvasChanged = jest.fn();
  render(<Harness onClosed={onClosed} onCanvasChanged={onCanvasChanged} />, {
    useRedux: true,
  });

  click('Publish');

  await waitFor(() => expect(onCanvasChanged).toHaveBeenCalledTimes(1));
  expect(onClosed).not.toHaveBeenCalled();
  // The rebase reports what happened; the refusal itself is not news.
  expect(mockToasts.addDangerToast).not.toHaveBeenCalled();
});

test('editing stays off until the rebase after a refused publish answers', async () => {
  fetchMock.post(commitEndpoint, {
    status: 409,
    body: { canvasChanged: true, error_type: 'CanvasRevisionConflict' },
  });
  let finishRebase = () => {};
  const onCanvasChanged = jest.fn(
    () =>
      new Promise<void>(resolve => {
        finishRebase = resolve;
      }),
  );
  const onBusyChange = jest.fn();
  render(
    <Harness
      onClosed={jest.fn()}
      onBusyChange={onBusyChange}
      onCanvasChanged={onCanvasChanged}
    />,
    { useRedux: true },
  );

  click('Publish');

  await waitFor(() => expect(onCanvasChanged).toHaveBeenCalledTimes(1));
  expect(screen.getByText('busy')).toBeInTheDocument();
  expect(onBusyChange).toHaveBeenLastCalledWith(true);

  finishRebase();

  await waitFor(() => expect(screen.getByText('free')).toBeInTheDocument());
  expect(onBusyChange).toHaveBeenLastCalledWith(false);
});

test('a publish refused because a widget was saved since hands the draft to a rebase too', async () => {
  fetchMock.post(commitEndpoint, {
    status: 409,
    body: {
      message: 'Widgets this draft changes were saved since',
      canvasChanged: false,
      error_type: 'WidgetRevisionConflict',
    },
  });
  const onCanvasChanged = jest.fn();
  render(<Harness onClosed={jest.fn()} onCanvasChanged={onCanvasChanged} />, {
    useRedux: true,
  });

  click('Publish');

  await waitFor(() => expect(onCanvasChanged).toHaveBeenCalledTimes(1));
  expect(mockToasts.addDangerToast).not.toHaveBeenCalled();
});

test('a publish refused for another reason is still reported', async () => {
  fetchMock.post(commitEndpoint, {
    status: 409,
    body: { message: 'Widgets changed', canvasChanged: false },
  });
  const onCanvasChanged = jest.fn();
  render(<Harness onClosed={jest.fn()} onCanvasChanged={onCanvasChanged} />, {
    useRedux: true,
  });

  click('Publish');

  await waitFor(() =>
    expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
      "This canvas changed while you were editing, so your changes couldn't be saved.",
    ),
  );
  expect(onCanvasChanged).not.toHaveBeenCalled();
});

test('saving says the changes were saved', async () => {
  fetchMock.post(commitEndpoint, { result: { revision: 5 } });
  renderHarness();

  click('Publish');

  await waitFor(() =>
    expect(mockToasts.addSuccessToast).toHaveBeenCalledWith('Changes saved'),
  );
});

test('discarding says the changes were discarded', async () => {
  fetchMock.delete(draftEndpoint, { result: 'deleted' });
  renderHarness();

  click('Discard');

  await waitFor(() =>
    expect(mockToasts.addSuccessToast).toHaveBeenCalledWith(
      'Changes discarded',
    ),
  );
});

test('a save the canvas has moved past says so without the API wording', async () => {
  fetchMock.post(commitEndpoint, {
    status: 409,
    body: {
      message:
        'The canvas changed since this draft started; start a new draft.',
    },
  });
  renderHarness();

  click('Publish');

  await waitFor(() =>
    expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
      "This canvas changed while you were editing, so your changes couldn't be saved.",
    ),
  );
});

test('a save behind a newer draft revision says to reload, not that it failed', async () => {
  fetchMock.post(commitEndpoint, {
    status: 409,
    body: {
      message: 'The draft changed since your revision; reload it.',
      error_type: 'DraftRevisionConflict',
    },
  });
  renderHarness();

  click('Publish');

  await waitFor(() =>
    expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
      'The draft changed since your revision; reload it.',
    ),
  );
});

test('changes that are gone say so without the API wording', async () => {
  fetchMock.delete(draftEndpoint, {
    status: 404,
    body: { message: 'Canvas draft not found.' },
  });
  renderHarness();

  click('Discard');

  await waitFor(() =>
    expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
      'These changes are no longer available. They were saved, discarded or expired elsewhere.',
    ),
  );
});

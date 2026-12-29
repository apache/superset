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
  createStore,
  fireEvent,
  render,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import { useStartDraft } from './useStartDraft';

const endpoint = 'glob:*/api/v1/canvas/*/draft';

beforeEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

/** The hook's two outputs, as a button and a word. */
function Harness({
  canvasId,
  onStarted,
}: {
  canvasId: number;
  onStarted: (token: string) => void;
}) {
  const { start, starting } = useStartDraft(canvasId, onStarted);
  return (
    <button type="button" onClick={start}>
      {starting ? 'starting' : 'idle'}
    </button>
  );
}

const renderHarness = (onStarted = jest.fn(), canvasId = 7) => {
  const view = render(<Harness canvasId={canvasId} onStarted={onStarted} />, {
    useRedux: true,
  });
  return { ...view, onStarted };
};

/**
 * Waits until the response has actually been handled.
 *
 * The request being *issued* is not enough: a `waitFor` on the call history is
 * satisfied the moment the POST goes out, so anything asserted after it runs
 * before the response continuation does, and a missing guard inside that
 * continuation still passes. `starting` is cleared in `finally`, which runs
 * only once the whole handler has.
 */
const settled = async () =>
  waitFor(() => expect(screen.getByRole('button')).toHaveTextContent('idle'));

test('starting a draft opens its token', async () => {
  fetchMock.post(endpoint, { result: { token: 'tok-123', revision: 0 } });
  const { onStarted } = renderHarness();

  fireEvent.click(screen.getByRole('button'));

  await waitFor(() => expect(onStarted).toHaveBeenCalledWith('tok-123'));
  expect(fetchMock.callHistory.calls()).toHaveLength(1);
});

test('a draft that cannot be started does not open anything', async () => {
  fetchMock.post(endpoint, 403);
  const { onStarted } = renderHarness();

  fireEvent.click(screen.getByRole('button'));

  await settled();
  expect(onStarted).not.toHaveBeenCalled();
  expect(fetchMock.callHistory.calls()).toHaveLength(1);
});

test('a response without a token is treated as a failure', async () => {
  fetchMock.post(endpoint, { result: { revision: 0 } });
  const { onStarted } = renderHarness();

  fireEvent.click(screen.getByRole('button'));

  await settled();
  expect(onStarted).not.toHaveBeenCalled();
  expect(fetchMock.callHistory.calls()).toHaveLength(1);
});

test('a draft that arrives after the canvas changed is not opened', async () => {
  // Starting a draft on one canvas and navigating to another before the
  // response: the token belongs to the first canvas, and opening it on the
  // second would show that canvas's draft and publish to it.
  let respond: () => void = () => {};
  const held = new Promise<Response>(resolve => {
    respond = () =>
      resolve(
        new Response(JSON.stringify({ result: { token: 'tok-123' } }), {
          headers: { 'Content-Type': 'application/json' },
        }),
      );
  });
  fetchMock.post(endpoint, () => held);
  const { rerender, onStarted } = renderHarness();

  fireEvent.click(screen.getByRole('button'));
  // The user moves on to another canvas before the draft comes back.
  rerender(<Harness canvasId={8} onStarted={onStarted} />);

  respond();

  // Only once the handler has run past the guard is the assertion meaningful.
  await settled();
  expect(onStarted).not.toHaveBeenCalled();
});

const startWithStore = async (result: Record<string, unknown>) => {
  fetchMock.post(endpoint, { result });
  const onStarted = jest.fn();
  const store = createStore({}, reducerIndex);
  render(<Harness canvasId={7} onStarted={onStarted} />, { store });
  fireEvent.click(screen.getByRole('button'));
  await settled();
  const texts = (
    store.getState() as unknown as { messageToasts: { text: string }[] }
  ).messageToasts.map(toast => toast.text);
  return { onStarted, texts };
};

test('reopening a draft that holds changes says so', async () => {
  const { onStarted, texts } = await startWithStore({
    token: 'tok-123',
    revision: 21,
    resumed: true,
    empty: false,
    dropped: [],
  });

  expect(onStarted).toHaveBeenCalledWith('tok-123');
  expect(texts).toHaveLength(1);
  expect(texts[0]).toContain('unsaved changes to this canvas');
});

test('a fresh or empty draft opens without a notice', async () => {
  const { texts } = await startWithStore({
    token: 'tok-123',
    revision: 0,
    resumed: true,
    empty: true,
  });

  expect(texts).toEqual([]);
});

test('a draft carried over unchecked says so', async () => {
  const { texts } = await startWithStore({
    token: 'tok-123',
    revision: 22,
    resumed: true,
    empty: false,
    dropped: [],
    unchecked: true,
  });

  expect(texts).toEqual(
    expect.arrayContaining([
      expect.stringContaining('were reopened'),
      expect.stringContaining('without checking'),
    ]),
  );
});

test('changes a reopened draft could not carry over are named', async () => {
  const { texts } = await startWithStore({
    token: 'tok-123',
    revision: 22,
    resumed: true,
    empty: false,
    dropped: [{ op: 'place', nodeId: 'b', title: null, reason: 'gone' }],
  });

  expect(texts).toHaveLength(2);
  expect(texts).toEqual(
    expect.arrayContaining([
      expect.stringContaining('were reopened'),
      // Named by what it was, never by an internal id.
      expect.stringMatching(/left out: a move$/),
    ]),
  );
});

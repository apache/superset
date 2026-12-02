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
import { act, render, screen, waitFor } from 'spec/helpers/testing-library';
import { logging } from '@apache-superset/core/utils';
import {
  announceDeferred,
  announceIfDeferred,
  deferredWrites,
  hasDeferralOracle,
  heldVersion,
  invalidateDeferrals,
  mayProceed,
  onDeferralsInvalidated,
  onDeferred,
  registerDeferralOracle,
  useDeferral,
  wouldDefer,
} from '.';

const oracleAnswering = (answers: Record<string, boolean>) => ({
  wouldDefer: jest.fn().mockResolvedValue(answers),
});

let warn: jest.SpyInstance;

beforeEach(() => {
  warn = jest.spyOn(logging, 'warn').mockImplementation(() => {});
});

afterEach(() => {
  warn.mockRestore();
});

test('with nothing registered, no write is held', async () => {
  // This is the reading that matches an install with no such extension, and
  // it is the one the host's own wording describes: writes apply.
  expect(hasDeferralOracle()).toBe(false);
  await expect(wouldDefer('dashboard', [1, 2])).resolves.toEqual({
    '1': false,
    '2': false,
  });
});

test('a registered oracle decides, and is asked once for the whole page', async () => {
  const oracle = oracleAnswering({ '1': true, '2': false });
  const registration = registerDeferralOracle(oracle);
  try {
    expect(hasDeferralOracle()).toBe(true);
    await expect(wouldDefer('dashboard', [1, 2])).resolves.toEqual({
      '1': true,
      '2': false,
    });
    expect(oracle.wouldDefer).toHaveBeenCalledTimes(1);
    expect(oracle.wouldDefer).toHaveBeenCalledWith('dashboard', [1, 2]);
  } finally {
    registration.dispose();
  }
});

test('an id the oracle did not answer for reads as not held', async () => {
  // Otherwise every caller has to special-case `undefined`, and the one that
  // forgets renders a dialog promising neither outcome.
  const registration = registerDeferralOracle(oracleAnswering({ '1': true }));
  try {
    await expect(wouldDefer('chart', [1, 2, 3])).resolves.toEqual({
      '1': true,
      '2': false,
      '3': false,
    });
  } finally {
    registration.dispose();
  }
});

test('a second oracle is refused rather than silently winning', async () => {
  // Two extensions deferring writes to one asset is not a case the host can
  // resolve: "either would hold it" and "both would hold it" are different
  // promises to make in a dialog. The deployment should find out at startup,
  // not through wrong copy.
  const first = oracleAnswering({ '1': true });
  const second = oracleAnswering({ '1': false });
  const registration = registerDeferralOracle(first);
  const refused = registerDeferralOracle(second);
  try {
    await expect(wouldDefer('dashboard', [1])).resolves.toEqual({ '1': true });
    expect(second.wouldDefer).not.toHaveBeenCalled();
    expect(warn).toHaveBeenCalledWith(
      expect.stringContaining('already registered'),
    );
  } finally {
    refused.dispose();
    registration.dispose();
  }
  // Disposing the refused registration must not have unregistered the first.
  expect(hasDeferralOracle()).toBe(false);
});

test('disposing puts the host back to deciding nothing', async () => {
  const registration = registerDeferralOracle(oracleAnswering({ '1': true }));
  registration.dispose();
  expect(hasDeferralOracle()).toBe(false);
  await expect(wouldDefer('dashboard', [1])).resolves.toEqual({ '1': false });
});

test('an oracle that throws is read as holding nothing', async () => {
  // A list page that cannot reach the extension still has to render, and the
  // wording it falls back to describes what the host itself does.
  const registration = registerDeferralOracle({
    wouldDefer: jest.fn().mockRejectedValue(new Error('unreachable')),
  });
  try {
    await expect(wouldDefer('dashboard', [7])).resolves.toEqual({
      '7': false,
    });
    expect(warn).toHaveBeenCalledWith(
      expect.stringContaining('failed'),
      expect.any(Error),
    );
  } finally {
    registration.dispose();
  }
});

test('an empty selection asks nothing', async () => {
  const oracle = oracleAnswering({});
  const registration = registerDeferralOracle(oracle);
  try {
    await expect(wouldDefer('dashboard', [])).resolves.toEqual({});
    expect(oracle.wouldDefer).not.toHaveBeenCalled();
  } finally {
    registration.dispose();
  }
});

describe('heldVersion', () => {
  test('with nothing registered, nothing is held', async () => {
    // Hydrating what the server sent is the host's own behaviour and it is
    // correct here, so there is no second path for a caller to get wrong.
    expect(hasDeferralOracle()).toBe(false);
    await expect(heldVersion('chart', 1)).resolves.toBeNull();
  });

  test('an oracle that does not answer this question holds nothing', async () => {
    // `heldVersion` is optional, so every oracle written against
    // `wouldDefer` alone stays valid rather than crashing the page that
    // asks.
    const registration = registerDeferralOracle(oracleAnswering({ '1': true }));
    try {
      await expect(heldVersion('chart', 1)).resolves.toBeNull();
    } finally {
      registration.dispose();
    }
  });

  test('an oracle that holds one answers with what to hydrate instead', async () => {
    const payload = { form_data: { viz_type: 'table' } };
    const oracle = {
      ...oracleAnswering({ '1': true }),
      heldVersion: jest.fn().mockResolvedValue(payload),
    };
    const registration = registerDeferralOracle(oracle);
    try {
      await expect(heldVersion('chart', 1)).resolves.toBe(payload);
      expect(oracle.heldVersion).toHaveBeenCalledWith('chart', 1);
    } finally {
      registration.dispose();
    }
  });

  test('an id is passed through as given, number or slug', async () => {
    // The oracle keys its own store; the host does not know whether that is
    // by id or by slug and must not decide for it.
    const oracle = {
      ...oracleAnswering({}),
      heldVersion: jest.fn().mockResolvedValue(null),
    };
    const registration = registerDeferralOracle(oracle);
    try {
      await heldVersion('dashboard', 'sales-overview');
      expect(oracle.heldVersion).toHaveBeenCalledWith(
        'dashboard',
        'sales-overview',
      );
    } finally {
      registration.dispose();
    }
  });

  test('an oracle holding nothing says so, however it says it', async () => {
    // `undefined` and `null` are one meaning here, normalised the way
    // `wouldDefer` normalises an unanswered id: one absent answer.
    const oracle = {
      ...oracleAnswering({}),
      heldVersion: jest.fn().mockResolvedValue(undefined),
    };
    const registration = registerDeferralOracle(oracle);
    try {
      await expect(heldVersion('chart', 1)).resolves.toBeNull();
    } finally {
      registration.dispose();
    }
  });

  test('an oracle that throws is read as holding nothing', async () => {
    // Explore still has to open. Falling back to the published chart is the
    // host's own behaviour, which is what it does with no extension at all.
    const registration = registerDeferralOracle({
      ...oracleAnswering({}),
      heldVersion: jest.fn().mockRejectedValue(new Error('unreachable')),
    });
    try {
      await expect(heldVersion('chart', 1)).resolves.toBeNull();
      expect(warn).toHaveBeenCalledWith(
        expect.stringContaining('failed'),
        expect.any(Error),
      );
    } finally {
      registration.dispose();
    }
  });

  test('disposing puts the host back to holding nothing', async () => {
    const registration = registerDeferralOracle({
      ...oracleAnswering({}),
      heldVersion: jest.fn().mockResolvedValue({ form_data: {} }),
    });
    registration.dispose();
    expect(hasDeferralOracle()).toBe(false);
    await expect(heldVersion('chart', 1)).resolves.toBeNull();
  });

  test('a refused second oracle is not asked', async () => {
    // The same rule `wouldDefer` has: two parties answering for one asset is
    // a configuration error, and the first registration keeps the question.
    const first = {
      ...oracleAnswering({}),
      heldVersion: jest.fn().mockResolvedValue(null),
    };
    const second = {
      ...oracleAnswering({}),
      heldVersion: jest.fn().mockResolvedValue({ form_data: {} }),
    };
    const registration = registerDeferralOracle(first);
    const refused = registerDeferralOracle(second);
    try {
      await expect(heldVersion('chart', 1)).resolves.toBeNull();
      expect(second.heldVersion).not.toHaveBeenCalled();
    } finally {
      refused.dispose();
      registration.dispose();
    }
  });
});

describe('mayProceed', () => {
  test('with nothing registered, the host goes ahead', async () => {
    expect(hasDeferralOracle()).toBe(false);
    await expect(mayProceed('edit', 'dashboard', 1)).resolves.toBe(true);
  });

  test('an oracle that does not answer this question goes ahead', async () => {
    // `mayProceed` is optional, so an oracle written against `wouldDefer`
    // alone stays valid rather than refusing every action.
    const registration = registerDeferralOracle(oracleAnswering({ '1': true }));
    try {
      await expect(mayProceed('edit', 'dashboard', 1)).resolves.toBe(true);
    } finally {
      registration.dispose();
    }
  });

  test('only an explicit false stops the host, and the intent reaches the oracle', async () => {
    // `edit` and `write` are different questions -- entering an editor and
    // saving out of one -- and the holder answers them differently.
    const oracle = {
      ...oracleAnswering({}),
      mayProceed: jest.fn().mockResolvedValue(false),
    };
    const registration = registerDeferralOracle(oracle);
    try {
      await expect(mayProceed('write', 'chart', 9)).resolves.toBe(false);
      expect(oracle.mayProceed).toHaveBeenCalledWith('write', 'chart', 9);
    } finally {
      registration.dispose();
    }
  });

  test('an oracle that answers nothing at all is read as permission', async () => {
    // What an oracle whose handler falls off its end resolves to. Reading
    // `undefined` as a refusal would lock an editor shut over a mistake in
    // the extension rather than a rule anybody wrote.
    const registration = registerDeferralOracle({
      ...oracleAnswering({}),
      mayProceed: jest.fn().mockResolvedValue(undefined),
    });
    try {
      await expect(mayProceed('edit', 'chart', 1)).resolves.toBe(true);
    } finally {
      registration.dispose();
    }
  });

  test('an oracle that throws is read as permission', async () => {
    // The server refuses a write it will not accept anyway, so a holder that
    // is down costs a clear refusal later rather than an editor nobody can
    // open now.
    const registration = registerDeferralOracle({
      ...oracleAnswering({}),
      mayProceed: jest.fn().mockRejectedValue(new Error('holder is down')),
    });
    try {
      await expect(mayProceed('edit', 'chart', 1)).resolves.toBe(true);
      expect(warn).toHaveBeenCalled();
    } finally {
      registration.dispose();
    }
  });
});

test('a deferral reaches the surfaces listening for one', () => {
  const heard: string[] = [];
  const subscription = onDeferred(write => heard.push(write.message));
  announceDeferred({ message: 'Held for review.' });
  subscription.dispose();
  announceDeferred({ message: 'After unsubscribing.' });
  expect(heard).toEqual(['Held for review.']);
});

test('an invalidation tells the asked surfaces to ask again', () => {
  const asked: number[] = [];
  const subscription = onDeferralsInvalidated(() => asked.push(1));
  invalidateDeferrals();
  invalidateDeferrals();
  subscription.dispose();
  invalidateDeferrals();
  // Twice, not three times: the third came after unsubscribing.
  expect(asked).toHaveLength(2);
});

describe('useDeferral', () => {
  const Row = ({ ids }: { ids: (number | string)[] }) => {
    const answers = useDeferral('dashboard', ids);
    return <span data-test="answers">{JSON.stringify(answers)}</span>;
  };

  const answersOnScreen = () =>
    JSON.parse(screen.getByTestId('answers').textContent || '{}');

  test('asks once for the whole page, not once per row', async () => {
    // A list needs an answer for every row it draws. Asking per row turns one
    // page render into a burst of requests.
    const oracle = oracleAnswering({ '1': true, '2': false, '3': false });
    const registration = registerDeferralOracle(oracle);
    try {
      render(<Row ids={[1, 2, 3]} />);
      await waitFor(() =>
        expect(answersOnScreen()).toEqual({
          '1': true,
          '2': false,
          '3': false,
        }),
      );
      expect(oracle.wouldDefer).toHaveBeenCalledTimes(1);
    } finally {
      act(() => {
        registration.dispose();
      });
    }
  });

  test('asks again when the party holding the rule says the answer moved', async () => {
    // Approving a change makes every later write to that asset governed, and
    // nothing about that is visible to this hook. A list that asked on mount
    // and never again goes on offering the wrong wording for its own row.
    let held = false;
    const registration = registerDeferralOracle({
      wouldDefer: jest.fn(async () => ({ '1': held })),
    });
    try {
      render(<Row ids={[1]} />);
      await waitFor(() => expect(answersOnScreen()).toEqual({ '1': false }));

      held = true;
      act(() => {
        invalidateDeferrals();
      });
      await waitFor(() => expect(answersOnScreen()).toEqual({ '1': true }));
    } finally {
      act(() => {
        registration.dispose();
      });
    }
  });

  test('a re-render with the same ids in another order asks nothing new', async () => {
    // The caller's array is a new identity on every render of a list, so
    // keying on it rather than on its contents fetches in a loop.
    const oracle = oracleAnswering({ '1': true, '2': true });
    const registration = registerDeferralOracle(oracle);
    try {
      const { rerender } = render(<Row ids={[1, 2]} />);
      await waitFor(() =>
        expect(answersOnScreen()).toEqual({
          '1': true,
          '2': true,
        }),
      );
      rerender(<Row ids={[2, 1]} />);
      await waitFor(() => expect(oracle.wouldDefer).toHaveBeenCalledTimes(1));
    } finally {
      act(() => {
        registration.dispose();
      });
    }
  });

  test('asks an oracle that registers after the surface has mounted', async () => {
    // The ordinary case, not an edge one: an extension registers its oracle
    // after the host has rendered, so a hook that asks only at mount asks
    // before there is anything to ask -- and then answers all-false for the
    // life of the page, wording every dialog as though nothing were held.
    render(<Row ids={[1]} />);
    await waitFor(() => expect(answersOnScreen()).toEqual({ '1': false }));

    const oracle = oracleAnswering({ '1': true });
    let registration: ReturnType<typeof registerDeferralOracle> | undefined;
    act(() => {
      registration = registerDeferralOracle(oracle);
    });
    try {
      await waitFor(() => expect(answersOnScreen()).toEqual({ '1': true }));
    } finally {
      act(() => {
        registration?.dispose();
      });
    }
  });

  test('ids reach the oracle with the type the caller held', async () => {
    // An oracle keys its own answer. One that keys by number stops matching
    // if the host turns the ids into strings on the way in, so it reports a
    // held asset as free through this hook while answering `wouldDefer`
    // correctly when asked directly.
    const oracle = oracleAnswering({ '1': true });
    const registration = registerDeferralOracle(oracle);
    try {
      render(<Row ids={[1]} />);
      await waitFor(() =>
        expect(oracle.wouldDefer).toHaveBeenCalledWith('dashboard', [1]),
      );
    } finally {
      act(() => {
        registration.dispose();
      });
    }
  });

  test('an id with a comma in it stays one id', async () => {
    // Slugs are ids here, and a dashboard may be slugged `sales,q4`.
    const oracle = oracleAnswering({});
    const registration = registerDeferralOracle(oracle);
    try {
      render(<Row ids={['sales,q4']} />);
      await waitFor(() =>
        expect(oracle.wouldDefer).toHaveBeenCalledWith('dashboard', [
          'sales,q4',
        ]),
      );
    } finally {
      act(() => {
        registration.dispose();
      });
    }
  });

  test('a late answer from an older question does not overwrite a newer one', async () => {
    // `ask` runs again on every deferral, on invalidation and when the oracle
    // changes, and nothing orders the replies. Without a sequence check the
    // slower of two overlapping questions is the answer the surface keeps --
    // and it is the one already out of date.
    const pending: ((answers: Record<string, boolean>) => void)[] = [];
    const registration = registerDeferralOracle({
      wouldDefer: jest.fn(
        () =>
          new Promise<Record<string, boolean>>(resolve => {
            pending.push(resolve);
          }),
      ),
    });
    try {
      render(<Row ids={[1]} />);
      await waitFor(() => expect(pending).toHaveLength(1));

      act(() => {
        invalidateDeferrals();
      });
      await waitFor(() => expect(pending).toHaveLength(2));

      // The newer question answers first, then the older one.
      await act(async () => {
        pending[1]({ '1': true });
      });
      await act(async () => {
        pending[0]({ '1': false });
      });

      expect(answersOnScreen()).toEqual({ '1': true });
    } finally {
      act(() => {
        registration.dispose();
      });
    }
  });

  test("a surface whose ids change does not read the previous ids' answers", async () => {
    // The map is keyed by the ids it was taken for. Handing back the old one
    // until the new answer lands reports rows nobody asked about, and leaves
    // the id now on screen reading as `undefined` rather than `false`.
    const registration = registerDeferralOracle({
      wouldDefer: jest.fn(
        async (_assetType: string, ids: (number | string)[]) =>
          Object.fromEntries(ids.map(id => [String(id), true])),
      ),
    });
    try {
      const { rerender } = render(<Row ids={[1]} />);
      await waitFor(() => expect(answersOnScreen()).toEqual({ '1': true }));

      rerender(<Row ids={[2]} />);
      expect(answersOnScreen()).toEqual({ '2': false });
      await waitFor(() => expect(answersOnScreen()).toEqual({ '2': true }));
    } finally {
      act(() => {
        registration.dispose();
      });
    }
  });

  test('stops standing behind its answers once the oracle goes away', async () => {
    // The other half of listening for registration. Keeping the last answers
    // after the oracle that gave them has gone would leave the surface
    // asserting a rule nothing is enforcing any more.
    const oracle = oracleAnswering({ '1': true });
    const registration = registerDeferralOracle(oracle);
    render(<Row ids={[1]} />);
    await waitFor(() => expect(answersOnScreen()).toEqual({ '1': true }));

    act(() => {
      registration.dispose();
    });
    await waitFor(() => expect(answersOnScreen()).toEqual({ '1': false }));
  });
});

test('with nothing registered the hook settles without a state update', async () => {
  // Answering empty first and correcting to all-false once the ids arrive
  // would re-render the surface around it for no change in answer, which is
  // enough to clear a controlled input -- a confirmation dialog asking the
  // reader to type DELETE loses what they have typed.
  let renders = 0;
  const Counted = () => {
    renders += 1;
    const answers = useDeferral('dashboard', [1, 2]);
    return <span data-test="answers">{JSON.stringify(answers)}</span>;
  };

  render(<Counted />);
  // Answered on the first render, not after a round trip.
  expect(JSON.parse(screen.getByTestId('answers').textContent || '{}')).toEqual(
    { '1': false, '2': false },
  );
  const afterMount = renders;
  await waitFor(() => expect(renders).toBe(afterMount));
  expect(renders).toBe(afterMount);
});

const accepted = (json: unknown) => ({
  json,
  response: new Response(null, { status: 202 }),
});

test('a marked acknowledgement is read as a held write', () => {
  const held = deferredWrites.read(
    accepted({
      deferred: true,
      message: 'Held for review.',
      id: 7,
      count: 2,
    }),
  );

  expect(held).toEqual({
    message: 'Held for review.',
    reference: { id: 7 },
    count: 2,
  });
});

test('a server that held a write without saying why still gets a sentence', () => {
  expect(deferredWrites.read(accepted({ deferred: true }))?.message).toBe(
    'Your changes were accepted but are not live yet.',
  );
});

test('a 202 from ordinary async work is not read as a held write', () => {
  // Superset answers 202 for a queued permission sync, global async chart
  // data, screenshots, thumbnails and async SQL Lab. Without the marker each
  // of these was read as a held write, and `id` out of an unrelated body
  // became the reference to it.
  expect(deferredWrites.read(accepted({ job_id: 'abc', id: 42 }))).toBeNull();
  expect(deferredWrites.read(accepted({ channel_id: 'c1' }))).toBeNull();
  expect(deferredWrites.read(accepted({}))).toBeNull();
});

test('a holder reference of another type is dropped rather than cast', () => {
  // The body is untyped JSON from whoever deferred the write. `id` is offered
  // to the host as a link target and `count` as a number to show, so a value
  // of another shape must not reach either through a cast that only claimed
  // it could not.
  const fallback = {
    message: 'Your changes were accepted but are not live yet.',
  };
  expect(deferredWrites.read(accepted({ deferred: true, id: null }))).toEqual(
    fallback,
  );
  expect(
    deferredWrites.read(
      accepted({ deferred: true, id: { x: 1 }, count: 'two' }),
    ),
  ).toEqual(fallback);
});

test('a slug identifies the holder as readily as a number', () => {
  expect(
    deferredWrites.read(accepted({ deferred: true, id: 'change-request-7' })),
  ).toEqual({
    message: 'Your changes were accepted but are not live yet.',
    reference: { id: 'change-request-7' },
  });
});

test('a bare Response reads as applied, because it carries no parsed body', () => {
  // The marker lives in a body `Response` has not read, and `.json` on one is
  // the method that would read it rather than the body itself. Callers pass
  // the `{ json, response }` pair a write resolves to.
  expect(
    deferredWrites.read(
      new Response(JSON.stringify({ deferred: true }), { status: 202 }),
    ),
  ).toBeNull();
});

test('a write that really applied is not read as a held one', () => {
  expect(
    deferredWrites.read({
      json: { deferred: true },
      response: new Response(null, { status: 200 }),
    }),
  ).toBeNull();
});

test('an extension can withdraw its oracle and register again', () => {
  // The reload case. Only one oracle may be registered, so without a way to
  // withdraw the first, a reloaded extension's second registration is
  // refused and its answers are silently the old build's.
  const first = oracleAnswering({ '1': true });
  const second = oracleAnswering({ '1': false });

  const registration = deferredWrites.registerOracle(first);
  expect(hasDeferralOracle()).toBe(true);

  registration.dispose();
  expect(hasDeferralOracle()).toBe(false);

  deferredWrites.registerOracle(second);
  expect(hasDeferralOracle()).toBe(true);
  expect(warn).not.toHaveBeenCalled();
});

test('a subscription handed to an extension is disposable', () => {
  const heard: (string | undefined)[] = [];
  const subscription = deferredWrites.onDidDefer(write =>
    heard.push(write.message),
  );

  announceDeferred({ message: 'one' });
  subscription.dispose();
  announceDeferred({ message: 'two' });

  expect(heard).toEqual(['one']);
});

const heldResponse = (body: Record<string, unknown> = {}) => ({
  response: { status: 202 },
  json: {
    deferred: true,
    message: 'Changes saved. Viewers still see the live version.',
    ...body,
  },
});

describe('announceIfDeferred', () => {
  test('an applied write is not announced and the caller carries on', () => {
    const heard: string[] = [];
    const subscription = onDeferred(write => heard.push(write.message));
    const show = jest.fn();

    const held = announceIfDeferred(
      { response: { status: 200 }, json: { result: { id: 1 } } },
      show,
    );
    subscription.dispose();

    expect(held).toBe(false);
    expect(show).not.toHaveBeenCalled();
    expect(heard).toEqual([]);
  });

  test('a held write is shown, announced, and reported to the caller', () => {
    const heard: unknown[] = [];
    const subscription = onDeferred(write => heard.push(write));
    const show = jest.fn();

    const held = announceIfDeferred(heldResponse({ id: 21, count: 1 }), show);
    subscription.dispose();

    expect(held).toBe(true);
    expect(show).toHaveBeenCalledWith(
      'Changes saved. Viewers still see the live version.',
    );
    expect(heard).toEqual([
      {
        message: 'Changes saved. Viewers still see the live version.',
        reference: { id: 21 },
        count: 1,
      },
    ]);
  });

  test("the message shown is the deferring party's, not the host's", () => {
    const show = jest.fn();
    announceIfDeferred(
      heldResponse({ message: 'Queued behind two others.' }),
      show,
    );
    expect(show).toHaveBeenCalledWith('Queued behind two others.');
  });

  test('a held write with no sentence falls back to what the host can be sure of', () => {
    const show = jest.fn();
    announceIfDeferred(
      { response: { status: 202 }, json: { deferred: true } },
      show,
    );
    expect(show).toHaveBeenCalledWith(
      'Your changes were accepted but are not live yet.',
    );
  });

  // The ordering is the reason this helper exists: a listener reads the
  // store, so announcing before the caller's surface has shown the message
  // publishes a half-applied state.
  test('the message is shown before the write is announced', () => {
    const order: string[] = [];
    const subscription = onDeferred(() => order.push('announced'));

    announceIfDeferred(heldResponse(), () => order.push('shown'));
    subscription.dispose();

    expect(order).toEqual(['shown', 'announced']);
  });

  test('a 202 that is ordinary async work is not a deferred write', () => {
    const show = jest.fn();
    // Superset answers 202 for queued permission syncs, screenshots and
    // async SQL Lab, where the result really is coming.
    const held = announceIfDeferred(
      { response: { status: 202 }, json: { result: { job_id: 7 } } },
      show,
    );
    expect(held).toBe(false);
    expect(show).not.toHaveBeenCalled();
  });
});

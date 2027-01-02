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
 * @fileoverview Host side of the deferred-write contract.
 *
 * `isDeferredWrite` answers after the fact. That is not enough on its own,
 * because some of the host's wording is chosen *before* the request goes
 * out: a delete dialog must promise either "moved to Recently Archived" or
 * "needs review before it is removed" while the asset is still there.
 *
 * Whether a write will be held is the deferring party's rule, so the host
 * asks an oracle an extension registers and takes "no" for an answer when
 * nothing is registered -- which is what keeps the extension's name out of
 * core.
 */

import { useEffect, useMemo, useState } from 'react';
import { deferredWriteMessage, isDeferredWrite } from '@superset-ui/core';
import type { deferredWrites as api } from '@apache-superset/core';
import { t } from '@apache-superset/core/translation';
import { logging } from '@apache-superset/core/utils';
import { Disposable } from '../models';
import { createEventEmitter, onExtensionFailure } from '../utils';

type DeferredWrite = api.DeferredWrite;
type DeferralOracle = api.DeferralOracle;

/**
 * One oracle at a time. Two extensions deferring the same write is not a
 * case the host can resolve, so a second registration is refused rather than
 * silently winning -- the deployment finds out at startup, not through wrong
 * copy in a dialog.
 */
let oracle: DeferralOracle | undefined;

const deferredEmitter = createEventEmitter<DeferredWrite>();

/**
 * Fires when the registered oracle arrives or goes away.
 *
 * Extensions register after the host has rendered, so a surface that asked
 * once at mount asked before there was an oracle -- and without this would
 * keep that all-false answer for the life of the page. Internal; host
 * surfaces reach it through `useDeferral`.
 */
const oracleEmitter = createEventEmitter<void>();

export function registerDeferralOracle(next: DeferralOracle): Disposable {
  if (oracle && oracle !== next) {
    logging.warn(
      'A deferral oracle is already registered; ignoring the second one. ' +
        'Only one extension may decide whether a write is held.',
    );
    return new Disposable(() => {});
  }
  const previous = oracle;
  let disposed = false;
  onExtensionFailure(() => {
    if (oracle !== (disposed ? undefined : next) || oracle === previous) return;
    oracle = previous;
    oracleEmitter.fire(undefined);
  });
  oracle = next;
  oracleEmitter.fire(undefined);
  return new Disposable(() => {
    if (!disposed && oracle === next) {
      disposed = true;
      oracle = undefined;
      oracleEmitter.fire(undefined);
    }
  });
}

/**
 * Would a write to each of these assets be held?
 *
 * Keyed by id as a string, so callers holding numeric ids and callers
 * holding slugs index the result the same way. All-false with no oracle
 * registered, and the same when one fails rather than an exception: a list
 * page that cannot reach the extension still has to render.
 */
export async function wouldDefer(
  assetType: string,
  assetIds: (number | string)[],
): Promise<Record<string, boolean>> {
  const none = Object.fromEntries(assetIds.map(id => [String(id), false]));
  if (!oracle || assetIds.length === 0) {
    return none;
  }
  try {
    const answered = await oracle.wouldDefer(assetType, assetIds);
    // Merged over `none` so an unanswered id reads as "not deferred" rather
    // than `undefined` at every use site.
    return { ...none, ...answered };
  } catch (error) {
    logging.warn('A deferral oracle failed; treating writes as applied', error);
    return none;
  }
}

/**
 * Ask whether the host may go ahead with something a person just asked for.
 *
 * `true` when nothing is registered, when the oracle does not implement it,
 * or when it throws: the server refuses a write it will not accept anyway,
 * so a broken holder must not be able to lock an editor shut.
 */
export async function mayProceed(
  intent: 'edit' | 'write',
  assetType: string,
  assetId: number | string,
): Promise<boolean> {
  if (!oracle?.mayProceed) {
    return true;
  }
  try {
    // Only an explicit `false` stops the host.
    return (await oracle.mayProceed(intent, assetType, assetId)) !== false;
  } catch (error) {
    logging.warn('A deferral oracle failed; letting the action proceed', error);
    return true;
  }
}

/**
 * What should be hydrated for this asset instead of the live one?
 *
 * `null` means hydrate the live asset, and is the answer for every way of
 * not getting one -- nothing registered, unimplemented, thrown, `undefined`
 * -- because opening what the server sent is correct in all four, leaving
 * callers no second code path to get wrong. The payload is `unknown`: its
 * shape belongs to the asset type.
 */
export async function heldVersion(
  assetType: string,
  assetId: number | string,
): Promise<unknown | null> {
  if (!oracle?.heldVersion) {
    return null;
  }
  try {
    // `?? null` so `undefined` reads as "nothing held".
    return (await oracle.heldVersion(assetType, assetId)) ?? null;
  } catch (error) {
    logging.warn('A deferral oracle failed; treating nothing as held', error);
    return null;
  }
}

/** Whether anything is deciding deferral at all. */
export function hasDeferralOracle(): boolean {
  return oracle !== undefined;
}

/**
 * Tell any listening surface that a write was deferred. Called once the save
 * path's own state is settled: a listener reads the store, so announcing
 * mid-sequence publishes a half-applied state.
 */
export function announceDeferred(write: DeferredWrite): void {
  deferredEmitter.fire(write);
}

export const onDeferred = deferredEmitter.subscribe;

/**
 * Previous answers may now be wrong. Approving or discarding a change, or
 * turning a rule off, are all invisible to the host, so the party holding
 * the rule says so and surfaces that asked earlier ask again.
 */
const invalidationEmitter = createEventEmitter<void>();

export function invalidateDeferrals(): void {
  invalidationEmitter.fire(undefined);
}

export const onDeferralsInvalidated = invalidationEmitter.subscribe;

/**
 * Ask the oracle for a set of rows: one request for the whole page, not one
 * per row. Re-asks when the ids change, when a write is deferred anywhere,
 * and when the rule-holder says earlier answers have moved on.
 *
 * With nothing registered it touches no state and answers all-false from the
 * first render. Answering empty and correcting later would re-render the
 * surface for no change in answer, which is enough to clear a controlled
 * input -- a dialog asking the reader to type DELETE loses what they typed.
 */
export function useDeferral(
  assetType: string,
  assetIds: (number | string)[],
): Record<string, boolean> {
  // JSON rather than a comma join, so an id keeps its type -- an oracle that
  // keys its answer by number still matches what it was asked -- and a slug
  // with a comma in it stays one id.
  const key = JSON.stringify(
    [...assetIds].sort((a, b) => String(a).localeCompare(String(b))),
  );
  const [answered, setAnswered] = useState<{
    key: string;
    answers: Record<string, boolean>;
  } | null>(null);

  useEffect(() => {
    let current = true;
    // Only the newest question may answer. `ask` runs again on every deferral,
    // on invalidation and when the oracle changes, so an older `wouldDefer`
    // resolving late -- including one asked of an oracle since disposed --
    // would otherwise overwrite the answer that replaced it.
    let latest = 0;
    const ids = JSON.parse(key) as (number | string)[];
    const ask = () => {
      latest += 1;
      const asked = latest;
      // Asked every time rather than once at mount: with no oracle there is
      // nothing to ask, but one may still arrive, and going back to `null`
      // when the last one leaves drops answers nobody stands behind any
      // more. Setting `null` over `null` is what React already ignores, so
      // the no-extension case still touches no state.
      if (!hasDeferralOracle()) {
        if (current) setAnswered(null);
        return;
      }
      wouldDefer(assetType, ids).then(answers => {
        if (current && asked === latest) setAnswered({ key, answers });
      });
    };
    ask();
    const subscriptions = [
      onDeferred(ask),
      onDeferralsInvalidated(ask),
      // Re-asks when an oracle is registered or replaced. An extension
      // registers after the host has rendered, so without this the only
      // answer this surface ever gets is the one taken before there was an
      // oracle to ask.
      oracleEmitter.subscribe(ask),
    ];
    return () => {
      current = false;
      subscriptions.forEach(subscription => subscription.dispose());
    };
  }, [assetType, key]);

  // Memoised on the contents, so a caller that spreads this into props does
  // not hand them a new object on every render.
  const nothingHeld = useMemo(
    () =>
      Object.fromEntries(
        (JSON.parse(key) as (number | string)[]).map(
          id => [String(id), false] as const,
        ),
      ),
    [key],
  );

  // An answer taken for other ids is not an answer for these: it is read as
  // all-false until the answer for the ids now being asked about arrives.
  return answered?.key === key ? answered.answers : nothingHeld;
}

/**
 * Read a response: a `DeferredWrite` when the write was accepted and not
 * applied, `null` when it really was applied.
 *
 * The message is whatever the deferring party wrote, because only they know
 * what happens next. The fallback is the host's, and deliberately says only
 * what the host can be sure of.
 */
export const read: api.DeferredWriteReader = response => {
  if (!isDeferredWrite(response)) {
    return null;
  }
  const body = (response as { json?: unknown })?.json ?? response;
  // Untyped JSON from the deferring party, so only values of the declared
  // types are passed on: `null`, an object or a numeric string must not reach
  // a link or a count through a cast that only claimed they could not.
  const held = body as { id?: unknown; count?: unknown } | undefined;
  const id = held?.id;
  const count = held?.count;
  return {
    message: deferredWriteMessage(
      body as Parameters<typeof deferredWriteMessage>[0],
      t('Your changes were accepted but are not live yet.'),
    ),
    ...(typeof id === 'number' || typeof id === 'string'
      ? { reference: { id } }
      : {}),
    ...(typeof count === 'number' ? { count } : {}),
  };
};

/**
 * Read a write response, and if it was held, say so and announce it.
 *
 * Every host call site that answers a held write with nothing but a message
 * needs the same three steps in the same order, and the order is the part
 * that is easy to get wrong: `announceDeferred` goes last, because a
 * listener reads the store and announcing mid-sequence publishes a
 * half-applied state. Doing it here means a new call site gets that for
 * free, and reads as one line:
 *
 * ```typescript
 * if (announceIfDeferred(response, addSuccessToast)) return;
 * ```
 *
 * `show` takes the message rather than the whole `DeferredWrite` because
 * the wording is the deferring party's and the host only has to display it.
 * A site that settles editor state as well -- clearing a dirty flag, closing
 * a confirm -- does that before calling this, or writes the three steps out
 * so the settling stays visible in order.
 *
 * @returns whether the write was held, so the caller can stop.
 */
export function announceIfDeferred(
  response: unknown,
  show: (message: string) => void,
): boolean {
  const deferred = read(response);
  if (!deferred) {
    return false;
  }
  show(deferred.message);
  announceDeferred(deferred);
  return true;
}

/** The namespace extensions see as `deferredWrites` on `@apache-superset/core`. */
export const deferredWrites: api.DeferredWritesApi = {
  read,
  announce: announceDeferred,
  onDidDefer: onDeferred,
  registerOracle: registerDeferralOracle,
  wouldDefer,
  heldVersion,
  mayProceed,
  invalidate: invalidateDeferrals,
};

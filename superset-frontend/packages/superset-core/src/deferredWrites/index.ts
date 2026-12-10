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
 * Writes that were accepted and not applied.
 *
 * An extension may stand between a save and the asset it would change -- a
 * four-eyes review, a scheduled publish, an external approval system -- and
 * answer `202` with the write recorded rather than performed. This namespace
 * is how the host reports that without knowing which extension did it, or
 * whether one is installed at all.
 *
 * A contract, not a feature: the host declares it so an extension can
 * answer, and nothing in core calls it yet.
 */

import { Disposable, Event } from '../common';

/** Why a write did not reach the asset, as the deferring party describes it. */
export interface DeferredWrite {
  /**
   * The sentence shown to whoever pressed the button, written by whoever
   * deferred the write -- "waiting on a reviewer", "scheduled for Monday".
   * The host shows it rather than composing its own.
   */
  message: string;
  /**
   * What is now holding the write, where there is something to point at: a
   * change request, a schedule entry, a ticket. Used only to offer a link;
   * its absence is normal.
   */
  reference?: { id: number | string; href?: string };
  /** How many writes this one response deferred. A bulk delete defers many. */
  count?: number;
}

/**
 * Whether a response is a write that was accepted and not applied.
 *
 * The shared client resolves such a response as a success, because it is
 * one: nothing failed. What must not happen is the host then reporting the
 * write as applied.
 */
export type DeferredWriteReader = (response: unknown) => DeferredWrite | null;

/**
 * A question asked *before* writing: would a write to this asset be held?
 *
 * A delete dialog cannot word itself without this -- "moved to Recently
 * Archived" and "needs review before it is removed" are different promises.
 * Whether a write is deferred is the extension's rule, and may depend on the
 * asset's history, so the host cannot work it out.
 */
export interface DeferralOracle {
  /** Per asset, askable in bulk: a list page needs one answer per row. */
  wouldDefer(
    assetType: string,
    assetIds: (number | string)[],
  ): Promise<Record<string, boolean>>;
  /**
   * Whether the host may start something a person has just asked for.
   *
   * Some rules are about starting the work rather than the write: an asset
   * someone else is already editing, an edit that would take a submitted
   * change off a queue. Discovering that when the save is refused is too
   * late -- the work is already done.
   *
   * Awaited, so the holder can put its own question to the person first.
   * `false` abandons the action silently, because the holder has just shown
   * them why. `intent` is in the host's own terms -- `edit` for entering an
   * editor, `write` for saving -- not the name of a button.
   *
   * Optional, and read as permission when absent or when the oracle throws:
   * a broken holder must not be able to lock an editor shut. It is awaited
   * without a time limit, because the holder may be putting its question to
   * the person, so one that never answers holds the action.
   */
  mayProceed?(
    intent: 'edit' | 'write',
    assetType: string,
    assetId: number | string,
  ): Promise<boolean>;

  /**
   * The payload to hydrate instead of the live asset, or `null` when nothing
   * is held.
   *
   * The author may already hold a version of their own, and hydrating the
   * published asset over it shows them their own work in a state they did
   * not leave it in, then saves on top of it.
   *
   * `unknown` because the shape belongs to the asset type -- a chart's is
   * form data, a dashboard's a layout -- so the caller casts to the shape it
   * already handles. One asset, not many, because this is asked when opening
   * one thing. Optional; an oracle without it is read as holding nothing.
   */
  heldVersion?(
    assetType: string,
    assetId: number | string,
  ): Promise<unknown | null>;
}

/**
 * Told when a write was deferred, so a surface can refresh itself: a list
 * that has just deferred one of its own rows is stale with no other way to
 * know. Returns its own unsubscribe, as the host's other events do.
 */
export type DeferralListener = (deferred: DeferredWrite) => void;

export interface DeferredWritesApi {
  /** Read a response. Returns null for a write that really was applied. */
  read: DeferredWriteReader;
  /** Announce one, for whoever deferred it. */
  announce(deferred: DeferredWrite): void;
  /** Hear about them. */
  onDidDefer: Event<DeferredWrite>;
  /**
   * Register the installed oracle. One at a time: two extensions both
   * claiming to defer the same write is a configuration error, not a case
   * to merge, and the second registration is refused so the conflict
   * surfaces at startup rather than in a dialog.
   */
  registerOracle(oracle: DeferralOracle): Disposable;
  /**
   * Ask whether writes to these assets would be held. Answers `false` for
   * every id asked about when no oracle is registered, or when one fails --
   * the same reading the host has when no extension is installed.
   */
  wouldDefer(
    assetType: string,
    assetIds: (number | string)[],
  ): Promise<Record<string, boolean>>;
  /**
   * Ask for the version of one asset the host should hydrate instead of the
   * live one. Answers `null` when nothing is held, when no oracle is
   * registered, and when the registered oracle does not answer this question
   * -- the same reading the host has with no extension installed.
   */
  heldVersion(
    assetType: string,
    assetId: number | string,
  ): Promise<unknown | null>;
  /** Ask whether the host may go ahead with an action. */
  mayProceed(
    intent: 'edit' | 'write',
    assetType: string,
    assetId: number | string,
  ): Promise<boolean>;
  /**
   * Say that previous answers may now be wrong.
   *
   * `onDidDefer` covers only one of the events that change an answer.
   * Approving a change, discarding one, or turning a rule off are invisible
   * to the host, so the party holding the rule says so and surfaces that
   * asked earlier ask again.
   */
  invalidate(): void;
}

/**
 * The callable surface: signatures only, as every other namespace here
 * declares them. The host installs the implementations on `window.superset`
 * and the loader hands these bindings to each extension.
 */
export declare function read(response: unknown): DeferredWrite | null;

/** Announce a write that was accepted and not applied. */
export declare function announce(deferred: DeferredWrite): void;

/** Hear about them. An `Event`: calling it returns a `Disposable`. */
export declare const onDidDefer: Event<DeferredWrite>;

/**
 * Offer to answer whether a write to an asset would be held.
 *
 * Dispose the result to withdraw the offer, which an extension that reloads
 * must do: only one oracle may be registered at a time, so its second
 * registration would otherwise be refused.
 */
export declare function registerOracle(oracle: DeferralOracle): Disposable;

/** Ask. All-false when nothing is registered. */
export declare function wouldDefer(
  assetType: string,
  assetIds: (number | string)[],
): Promise<Record<string, boolean>>;

/** Ask whether the host may go ahead. `true` when nothing objects. */
export declare function mayProceed(
  intent: 'edit' | 'write',
  assetType: string,
  assetId: number | string,
): Promise<boolean>;

/** Ask what to hydrate instead of the live asset. `null` when nothing is held. */
export declare function heldVersion(
  assetType: string,
  assetId: number | string,
): Promise<unknown | null>;

/** Say that previous answers may now be wrong. */
export declare function invalidate(): void;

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
import type { common as core } from '@apache-superset/core';
import { logging } from '@apache-superset/core/utils';

type Callback = () => void;

interface Activation {
  readonly id: symbol;
  subscriptions: Callback[];
  undo: Callback[];
  commit: Set<Callback>;
}

let activation: Activation | undefined;

/**
 * Capture registrations only for the synchronous call to the entry point.
 * Extending this scope across an await would mix parallel container loads.
 */
export function runExtensionFactory(factory: () => unknown): void {
  const parent = activation;
  const scope: Activation = {
    id: Symbol(),
    subscriptions: [],
    undo: [],
    commit: new Set(),
  };
  activation = scope;
  try {
    factory();
  } catch (error) {
    activation = undefined;
    // A failed extension must not react to its own unregistration events.
    for (const restore of [...scope.subscriptions, ...scope.undo.reverse()]) {
      try {
        restore();
      } catch (cleanupError) {
        logging.error(
          'Failed to roll back an extension registration',
          cleanupError,
        );
      }
    }
    throw error;
  } finally {
    activation = parent;
  }
  scope.commit.forEach(commit => commit());
}

/** Record the inverse of a registration only while an extension loads. */
export function onExtensionFailure(restore: Callback): void {
  activation?.undo.push(restore);
}

/** Detach listeners before undoing the registrations they observe. */
export function trackSubscription(unsubscribe: Callback): void {
  activation?.subscriptions.push(unsubscribe);
}

/** Defer irreversible writes until the entry point returns successfully. */
export function afterExtensionLoad(commit: Callback): void {
  if (activation) {
    activation.commit.add(commit);
  } else {
    commit();
  }
}

/** Unlike disposal, rollback must put back a displaced registration. */
export function setRegistration<K, V>(
  registry: Map<K, V>,
  key: K,
  value: V,
): void {
  if (activation) {
    const previous = registry.get(key);
    activation.undo.push(() => {
      // A listener outside this activation may have replaced the same key.
      if (registry.get(key) !== value) return;
      if (previous === undefined) {
        registry.delete(key);
      } else {
        registry.set(key, previous);
      }
    });
  }
  registry.set(key, value);
}

type Listener<T> = (e: T) => unknown;

/** A stateless event emitter exposing a VS Code-style `event` subscriber. */
export interface EventEmitter<T> {
  /** Notifies every current subscriber with `value`. */
  fire(value: T): void;
  /** Registers a listener; returns a Disposable that removes it. */
  subscribe: core.Event<T>;
}

/** An event emitter that also retains the last fired value. */
export interface ValueEventEmitter<T> extends EventEmitter<T> {
  /** Returns the value last passed to {@link fire} (or the initial value). */
  getCurrent(): T;
}

/**
 * Creates a stateless event emitter. Listeners registered via `event` receive
 * every subsequent `fire`; a returned Disposable removes the listener.
 */
export function createEventEmitter<T>(): EventEmitter<T> {
  // A long-lived listener must not retain the activation's rollback callbacks.
  const listeners = new Map<Listener<T>, symbol | undefined>();
  const subscribe: core.Event<T> = (listener, thisArgs) => {
    const bound = thisArgs ? listener.bind(thisArgs) : listener;
    const dispose = () => listeners.delete(bound);
    if (!listeners.has(bound)) {
      listeners.set(bound, activation?.id);
      trackSubscription(dispose);
    }
    return { dispose };
  };
  return {
    // A listener may contribute to its own activation. A host or sibling
    // listener runs independently of the entry point that fired the event.
    fire: value =>
      listeners.forEach((owner, fn) => {
        const current = activation;
        if (owner !== current?.id) activation = undefined;
        try {
          fn(value);
        } catch (error) {
          logging.error('An event listener threw; continuing.', error);
        } finally {
          activation = current;
        }
      }),
    subscribe,
  };
}

/**
 * Creates a value event emitter seeded with `initial`. Behaves like
 * {@link createEventEmitter} but also tracks the last fired value, readable
 * via `getCurrent` — useful for state that is both observed and queried.
 */
export function createValueEventEmitter<T>(initial: T): ValueEventEmitter<T> {
  const { fire, subscribe } = createEventEmitter<T>();
  let current = initial;
  return {
    fire: value => {
      current = value;
      fire(value);
    },
    subscribe,
    getCurrent: () => current,
  };
}

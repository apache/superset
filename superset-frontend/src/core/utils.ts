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

// A host listener can synchronously fire another event back into a loading extension.
const activeScopes = new Map<symbol, Activation>();
let activation: Activation | undefined;
// A sibling listener runs outside the activation, but its writes can still
// observe temporary state. Flush them once the outermost factory settles.
let pendingWrites: Set<Callback> | undefined;

/**
 * Capture registrations only for the synchronous call to the entry point.
 * Extending this scope across an await would mix parallel container loads.
 */
export function runExtensionFactory(factory: () => unknown): void {
  const parent = activation;
  const outerWrites = pendingWrites;
  const writes = outerWrites ?? new Set<Callback>();
  const scope: Activation = {
    id: Symbol(),
    subscriptions: [],
    undo: [],
    commit: new Set(),
  };
  activation = scope;
  pendingWrites = writes;
  try {
    activeScopes.set(scope.id, scope);
    try {
      factory();
    } finally {
      activeScopes.delete(scope.id);
    }
    scope.commit.forEach(commit => writes.add(commit));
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
    pendingWrites = outerWrites;
    if (!outerWrites) writes.forEach(commit => commit());
  }
}

/** Record the inverse of a registration only while an extension loads. */
export function onExtensionFailure(restore: Callback): void {
  activation?.undo.push(restore);
}

/** Detach listeners before undoing the registrations they observe. */
export function trackSubscription(unsubscribe: Callback): void {
  activation?.subscriptions.push(unsubscribe);
}

/** Discard a failed factory's writes and persist surviving changes after rollback. */
export function afterExtensionLoad(commit: Callback): void {
  const queue = activation?.commit ?? pendingWrites;
  if (queue) {
    queue.add(commit);
  } else {
    commit();
  }
}

/**
 * Return a remover for this entry only. If it is disposed before the factory
 * throws, rollback can still restore its predecessor while the slot is free.
 */
export function setRegistration<K, V>(
  registry: Map<K, V>,
  key: K,
  value: V,
  onRestore?: (previous: V | undefined, disposed: boolean) => void,
): () => boolean {
  let disposed = false;
  if (activation) {
    const previous = registry.get(key);
    activation.undo.push(() => {
      // A listener outside this activation may have replaced the same key.
      if (disposed ? registry.has(key) : registry.get(key) !== value) return;
      if (previous === undefined) {
        registry.delete(key);
      } else {
        registry.set(key, previous);
      }
      onRestore?.(previous, disposed);
    });
  }
  registry.set(key, value);
  return () => {
    if (disposed || registry.get(key) !== value) return false;
    disposed = registry.delete(key);
    return disposed;
  };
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
        activation = owner === undefined ? undefined : activeScopes.get(owner);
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

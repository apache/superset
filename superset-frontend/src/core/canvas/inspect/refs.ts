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
 * @fileoverview Refs: the short names an outline gives the elements that take
 * input, so an action can find them again. An element keeps its ref across
 * outlines for as long as it stays on the page.
 *
 * Held weakly: a widget that re-renders drops its old elements, and a ref
 * must not keep them alive.
 */

interface Entry {
  element: WeakRef<Element>;
  /** The element the outline was taken of, read again after an action. */
  root: WeakRef<Element>;
}

const entries = new Map<string, Entry>();
const refs = new WeakMap<Element, string>();
let last = 0;

/** The ref of `element`, in an outline taken of `root`. */
export function refFor(element: Element, root: Element): string {
  let ref = refs.get(element);
  if (ref === undefined) {
    last += 1;
    ref = `e${last}`;
    refs.set(element, ref);
  }
  entries.set(ref, { element: new WeakRef(element), root: new WeakRef(root) });
  return ref;
}

/** The ref an earlier outline gave `element`, if any. */
export function existingRef(element: Element): string | undefined {
  const ref = refs.get(element);
  return ref !== undefined && entries.has(ref) ? ref : undefined;
}

/** The element `ref` names and the root it was outlined in, while on the page. */
export function resolveRef(
  ref: string,
): { element: Element; root: Element } | undefined {
  const entry = entries.get(ref);
  const element = entry?.element.deref();
  const root = entry?.root.deref();
  if (!element?.isConnected || !root?.isConnected) {
    entries.delete(ref);
    return undefined;
  }
  return { element, root };
}

/** Forgets refs whose elements left the page. */
export function pruneRefs(): void {
  entries.forEach((entry, ref) => {
    if (!entry.element.deref()?.isConnected) entries.delete(ref);
  });
}

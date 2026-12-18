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
 * @fileoverview The inspect kit: reads any element the way a person sees it
 * and acts on it the way a person would, whatever framework or chart library
 * drew it. It reads the page's structure, never what its text says, so it
 * works in every language.
 *
 * It backs `canvas.inspectWidget` and `canvas.actOnWidget`. A widget
 * renderer that draws widgets with this frontend can run it in its own page
 * to answer `preview_widget` with an outline and checks.
 */

import type { canvas as canvasApi } from '@apache-superset/core';
import { perform } from './act';
import { findChecks } from './checks';
import { outline } from './outline';
import { existingRef, pruneRefs, refFor, resolveRef } from './refs';
import { settle } from './settle';

const DEFAULT_LAYERS: canvasApi.InspectLayer[] = ['outline', 'checks'];
const DEFAULT_TIMEOUT_MS = 5000;

/** The nearest ref an outline gave `element` or what holds it, in `root`. */
function refNear(element: Element, root: Element): string | undefined {
  for (
    let current: Element | null = element;
    current && root.contains(current);
    current = current.parentElement
  ) {
    const ref = existingRef(current);
    if (ref !== undefined) return ref;
    if (current === root) break;
  }
  return undefined;
}

/**
 * Reads `element` once it has settled: its outline, the problems it shows
 * and, when asked, its picture.
 */
export async function inspect(
  element: Element,
  options: canvasApi.InspectOptions = {},
): Promise<canvasApi.WidgetInspection> {
  const layers = new Set(options.layers ?? DEFAULT_LAYERS);
  const settled = await settle(element, options.timeout ?? DEFAULT_TIMEOUT_MS);
  pruneRefs();
  const result: canvasApi.WidgetInspection = {};
  if (layers.has('outline')) {
    result.outline = outline(element, target => refFor(target, element));
  }
  if (layers.has('checks')) {
    result.checks = findChecks(element, settled, target =>
      layers.has('outline') ? refNear(target, element) : undefined,
    );
  }
  if (layers.has('picture')) {
    const { takePicture } = await import('./picture');
    result.picture = await takePicture(element);
  }
  return result;
}

/**
 * Acts on the element `ref` names, then reads the element its outline was
 * taken of again.
 */
export async function act(
  ref: string,
  action: canvasApi.WidgetAction,
  options: canvasApi.InspectOptions = {},
): Promise<canvasApi.WidgetInspection> {
  const target = resolveRef(ref);
  if (!target) {
    throw new Error(
      `Nothing on the page has the ref ${ref} any more; inspect the widget again for fresh refs.`,
    );
  }
  await perform(target.element, action);
  return inspect(target.root, options);
}

/**
 * The element showing a placement's widget on the open canvas, without the
 * handles the canvas adds while editing. The canvas grid marks each
 * placement's box with `data-node-id` and its content with `canvas-content`.
 */
export function placementElement(
  nodeId: string,
  root: ParentNode = document,
): Element | undefined {
  const box = Array.from(root.querySelectorAll('[data-node-id]')).find(
    element => element.getAttribute('data-node-id') === nodeId,
  );
  return box?.querySelector('.canvas-content') ?? box;
}

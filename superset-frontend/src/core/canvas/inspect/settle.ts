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
 * @fileoverview Waiting for a widget to settle: done loading (nothing in it
 * is `aria-busy`), and neither its elements nor its drawings changed for a
 * moment. Canvas drawings count, so a chart is read after its animation,
 * not halfway through.
 */

import { isHidden } from './aria';
import { digest } from './pixels';

/** How long nothing may change for the widget to count as settled. */
const QUIET_MS = 300;
const POLL_MS = 100;
const MAX_CANVASES = 10;

export type Settled = 'settled' | 'busy' | 'changing';

export const isBusy = (root: Element): boolean =>
  root.matches('[aria-busy="true"]') ||
  root.querySelector('[aria-busy="true"]') !== null;

const sleep = (ms: number) =>
  new Promise<void>(resolve => {
    setTimeout(resolve, ms);
  });

function drawings(root: Element): string {
  return Array.from(root.querySelectorAll('canvas'))
    .filter(canvas => !isHidden(canvas))
    .slice(0, MAX_CANVASES)
    .map(digest)
    .join('|');
}

/**
 * Waits up to `timeout` milliseconds for `root` to settle. Says why it
 * stopped waiting: settled, still loading, or still changing.
 */
export async function settle(root: Element, timeout: number): Promise<Settled> {
  let mutations = 0;
  const observer = new MutationObserver(() => {
    mutations += 1;
  });
  observer.observe(root, {
    attributes: true,
    characterData: true,
    childList: true,
    subtree: true,
  });
  try {
    const deadline = Date.now() + timeout;
    let last = `${mutations}/${drawings(root)}`;
    let quietSince = Date.now();
    while (Date.now() < deadline) {
      await sleep(Math.min(POLL_MS, Math.max(0, deadline - Date.now())));
      const now = `${mutations}/${drawings(root)}`;
      if (now !== last || isBusy(root)) {
        last = now;
        quietSince = Date.now();
      } else if (Date.now() - quietSince >= QUIET_MS) {
        return 'settled';
      }
    }
    if (isBusy(root)) return 'busy';
    return Date.now() - quietSince >= Math.min(QUIET_MS, timeout)
      ? 'settled'
      : 'changing';
  } finally {
    observer.disconnect();
  }
}

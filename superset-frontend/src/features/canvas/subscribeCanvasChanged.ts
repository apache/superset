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
import {
  subscribeRealtime,
  subscribeRealtimeOpen,
} from 'src/middleware/realtime';

export const REFETCH_DEBOUNCE_MS = 300;

/**
 * Calls `onChanged` when one canvas changed, debounced.
 *
 * A canvas has more than one source to keep current — its definition and its
 * properties are separate endpoints — and each refetches off the same
 * `entity.changed` nudge, which carries only the entity id. Nudges are not
 * replayed, so a reconnect refetches too.
 *
 * Returns an unsubscribe function.
 */
export function subscribeCanvasChanged(
  canvasId: number,
  onChanged: () => void,
): () => void {
  let debounce: ReturnType<typeof setTimeout> | undefined;
  const scheduleLoad = () => {
    if (debounce !== undefined) return;
    debounce = setTimeout(() => {
      debounce = undefined;
      onChanged();
    }, REFETCH_DEBOUNCE_MS);
  };

  const unsubscribe = subscribeRealtime('entity.changed', payload => {
    if (!payload || typeof payload !== 'object') return;
    const { entity_type: entityType, id } = payload as {
      entity_type?: unknown;
      id?: unknown;
    };
    if (entityType === 'canvas' && String(id) === String(canvasId)) {
      scheduleLoad();
    }
  });
  const unsubscribeOpen = subscribeRealtimeOpen(reason => {
    if (reason === 'reconnect') scheduleLoad();
  });

  return () => {
    unsubscribe();
    unsubscribeOpen();
    if (debounce !== undefined) clearTimeout(debounce);
  };
}

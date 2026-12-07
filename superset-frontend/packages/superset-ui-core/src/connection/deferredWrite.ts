/*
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

import { HTTP_STATUS_ACCEPTED } from './constants';
import { JsonObject, JsonResponse } from './types';

/**
 * A write that the server accepted without applying.
 *
 * `202 Accepted` means the request was accepted but not acted on: the entity
 * is unchanged and the body carries no updated copy of it.
 *
 * The trap is that `Response.ok` is true for 202, so a handler checking only
 * `ok` treats the write as applied -- reading a `result` that is not there,
 * syncing local state from a change that did not happen, and telling the
 * author their edit is live when viewers cannot see it.
 */
export interface DeferredWriteBody extends JsonObject {
  /**
   * Marks this response as a write accepted without being applied.
   *
   * Required, because the status code alone cannot say it: Superset answers
   * `202` for ordinary asynchronous work too -- `sync_permissions`, global
   * async chart data, screenshots, thumbnails, async SQL Lab -- where the
   * work is running and its result is coming.
   */
  deferred: true;
  /** A sentence to show the author, explaining what became of their write. */
  message?: string;
  /**
   * What is now holding the write, where there is something to point at.
   * Read into `DeferredWrite.reference.id`, and only when it is a number or
   * a string -- it identifies the holder, not the asset.
   */
  id?: number | string;
  /** How many writes this one response deferred. A bulk delete defers many. */
  count?: number;
}

/**
 * Whether a successful write response was an acknowledgement, not a result.
 *
 * Pass the `{ json, response }` pair a `SupersetClient` write resolves to. A
 * bare `Response` always reads as applied, because the marker is in a body it
 * has not parsed. Both halves have to hold: the status is `202`, and the body
 * says `deferred: true` (see {@link DeferredWriteBody.deferred}).
 *
 * @example
 * ```typescript
 * const result = await SupersetClient.put({ endpoint, jsonPayload });
 * if (isDeferredWrite(result)) {
 *   // Nothing changed. Do not apply `result.json` as an update.
 *   return;
 * }
 * ```
 */
export function isDeferredWrite(
  result: JsonResponse | Response | { response?: Response } | unknown,
): boolean {
  if (!result || typeof result !== 'object') {
    return false;
  }
  const { status, response } = result as {
    status?: unknown;
    response?: { status?: unknown };
  };
  // A `Response` carries the status itself; the client's `{ json, response }`
  // pair carries it one level down. Both, so loosely typed write handlers
  // need no casts to ask.
  const code = typeof status === 'number' ? status : response?.status;
  if (code !== HTTP_STATUS_ACCEPTED) {
    return false;
  }
  // Parsed body under `json`, or the object itself where a caller already
  // unwrapped it. A bare `Response` has no parsed body and so cannot carry
  // the marker.
  const body = (result as { json?: unknown }).json ?? result;
  return (
    !!body &&
    typeof body === 'object' &&
    (body as { deferred?: unknown }).deferred === true
  );
}

/**
 * The sentence a deferred write wants shown, or the caller's fallback.
 *
 * Only the server knows why a write was held, so its wording wins. The
 * fallback covers a server that deferred without saying why.
 */
export function deferredWriteMessage(
  body: JsonObject | undefined | null,
  fallback: string,
): string {
  const message = (body as DeferredWriteBody | undefined)?.message;
  return typeof message === 'string' && message ? message : fallback;
}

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
  ClientErrorObject,
  getClientErrorObject,
  parseErrorJson,
  SupersetApiError,
} from '@superset-ui/core';

const UNPROCESSABLE_ENTITY = 422;

export type SaveRefusal = { reason: string; code?: string };

const firstErrorCode = (parsed: ClientErrorObject): string | undefined => {
  const first: unknown = parsed.errors?.[0];
  const code =
    first && typeof first === 'object' && 'code' in first
      ? first.code
      : undefined;
  return typeof code === 'string' ? code : undefined;
};

/**
 * Returns the server's reason (and error code, when present) when a
 * dashboard save is refused with a 422 validation error, e.g. auto-refresh
 * prohibited, and undefined for any other failure so callers can keep their
 * usual handling.
 */
export async function getSaveRefusal(
  error: unknown,
): Promise<SaveRefusal | undefined> {
  let parsed: ClientErrorObject | undefined;
  let fallback: string | undefined;
  if (error instanceof SupersetApiError) {
    if (error.status !== UNPROCESSABLE_ENTITY) {
      return undefined;
    }
    const original = error.originalError;
    if (
      original &&
      typeof original === 'object' &&
      !Array.isArray(original) &&
      !(original instanceof Error) &&
      !(original instanceof Response)
    ) {
      parsed = parseErrorJson(original);
    }
    fallback = error.message;
  } else if (
    error instanceof Response &&
    error.status === UNPROCESSABLE_ENTITY
  ) {
    parsed = await getClientErrorObject(error);
  } else {
    return undefined;
  }
  const reason = parsed?.error || fallback;
  if (typeof reason !== 'string' || !reason.trim()) {
    return undefined;
  }
  return { reason, code: parsed && firstErrorCode(parsed) };
}

export default async function getSaveRefusalReason(
  error: unknown,
): Promise<string | undefined> {
  return (await getSaveRefusal(error))?.reason;
}
